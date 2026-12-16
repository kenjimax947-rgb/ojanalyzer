import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from statistics import median
from urllib.parse import quote

import requests
from flask import Flask, abort, g, jsonify, redirect, render_template, request, session
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from notebook import SCHEMA as NOTEBOOK_SCHEMA, entry_counts, register_notebook

app = Flask(__name__)
app.jinja_env.globals["version"] = "2.0.0"
if os.environ.get("CF_TRUST_PROXY") == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
app.config.update(
    SECRET_KEY=os.environ.get("CF_SECRET_KEY"),
    DATABASE=os.environ.get("CF_DATABASE", str(Path(app.instance_path) / "accounts.sqlite3")),
    SESSION_COOKIE_NAME="cf_analyzer_session",
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=8192,
)
PLATFORMS = {
    "Codeforces": "https://codeforces.com/profile/",
    "洛谷": "https://www.luogu.com.cn/user/",
    "AtCoder": "https://atcoder.jp/users/",
}


def database():
    if "db" not in g:
        path = Path(app.config["DATABASE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(path, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
        g.db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS oj_accounts (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                platform TEXT NOT NULL COLLATE NOCASE, handle TEXT NOT NULL,
                PRIMARY KEY (user_id, platform)
            );
            CREATE TABLE IF NOT EXISTS auth_attempts (
                address TEXT PRIMARY KEY, bucket INTEGER NOT NULL, count INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS recovery (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                code_hash BLOB, revision INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS previous_handles (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                digest BLOB NOT NULL, PRIMARY KEY(user_id, digest)
            );
        """)
        g.db.executescript(NOTEBOOK_SCHEMA)
    return g.db


register_notebook(app, database)


@app.teardown_appcontext
def close_database(_error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.before_request
def check_session():
    if "user_id" in session:
        row = database().execute("SELECT revision FROM recovery WHERE user_id=?",
                                 (session["user_id"],)).fetchone()
        if session.get("revision", 0) != (row[0] if row else 0):
            session.clear()


@app.before_request
def require_secure_transport():
    if app.config["TESTING"] or app.config.get("LOCAL_DEVELOPMENT"):
        return
    if not request.is_secure or not app.secret_key:
        abort(503, "请通过 HTTPS 访问刷题主页。")


@app.after_request
def private_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response


def too_many_attempts(db):
    address = request.remote_addr or "unknown"
    bucket = int(time.time()) // 300
    with db:
        db.execute("DELETE FROM auth_attempts WHERE bucket < ?", (bucket,))
        count = db.execute("""
            INSERT INTO auth_attempts VALUES (?, ?, 1)
            ON CONFLICT(address) DO UPDATE SET count=count+1 RETURNING count
        """, (address, bucket)).fetchone()[0]
    return count > 20


def recovery_digest(user_id, kind, value):
    key = app.secret_key
    return hmac.digest(key.encode() if isinstance(key, str) else key,
                       f"{kind}:{user_id}:{value.strip().casefold()}".encode(), "sha256")


def issue_code(db, user_id):
    if too_many_attempts(db):
        return "尝试次数过多，请稍后再试。", None
    password_hash = db.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()[0]
    if not check_password_hash(password_hash, request.form.get("password", "")):
        return "当前密码不正确。", None
    code = secrets.token_hex(16)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM users JOIN oj_accounts ON users.id=oj_accounts.user_id "
                          "WHERE users.id=? AND password_hash=?", (user_id, password_hash)).fetchone():
            return "请先绑定一个 OJ 账号并确认登录状态。", None
        db.execute("""INSERT INTO recovery(user_id,code_hash) VALUES (?,?)
                      ON CONFLICT(user_id) DO UPDATE SET code_hash=excluded.code_hash""",
                   (user_id, recovery_digest(user_id, "code", code)))
    return None, "-".join(code[i:i+4] for i in range(0, len(code), 4))


def reset_password(db, username, password):
    if password != request.form.get("confirm"):
        return "两次输入的新密码不一致。"
    failure = "找回信息不匹配或恢复码已失效，请检查后重试。"
    code = request.form.get("code", "").replace("-", "").strip()
    answer = request.form.get("answer", "").strip()
    if not re.fullmatch("[a-fA-F0-9]{32}", code) or not 1 <= len(answer) <= 64:
        return failure
    row = db.execute("""SELECT user_id, code_hash FROM users JOIN recovery
                        ON users.id=recovery.user_id WHERE username=?""", (username,)).fetchone()
    uid = row["user_id"] if row else 0
    digest = recovery_digest(uid, "code", code)
    if not secrets.compare_digest(digest, (row and row["code_hash"]) or bytes(32)) or not row:
        return failure
    if not (any(r[0].casefold() == answer.casefold() for r in db.execute(
            "SELECT handle FROM oj_accounts WHERE user_id=?", (uid,)))
            or db.execute("SELECT 1 FROM previous_handles WHERE user_id=? AND digest=?",
                          (uid, recovery_digest(uid, "handle", answer))).fetchone()):
        return failure
    new_hash = generate_password_hash(password)
    with db:
        if not db.execute("UPDATE recovery SET code_hash=NULL, revision=revision+1 "
                          "WHERE user_id=? AND code_hash=?", (uid, digest)).rowcount:
            return failure
        db.execute("UPDATE users SET password_hash=? WHERE id=?", (new_hash, uid))
    session.clear()
    session["reset_done"] = True
    return None


def authenticate(db, action):
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not re.fullmatch(r"[A-Za-z0-9_\-]{3,32}", username) or not 8 <= len(password) <= 128:
        return "用户名需为 3–32 位字母、数字、下划线或短横线，密码需为 8–128 位。"
    if too_many_attempts(db):
        return "尝试次数过多，请稍后再试。"
    if action == "reset":
        return reset_password(db, username, password)
    revision = 0
    if action == "register":
        try:
            with db:
                user_id = db.execute("INSERT INTO users(username, password_hash) VALUES (?, ?)",
                                     (username, generate_password_hash(password))).lastrowid
        except sqlite3.IntegrityError:
            return "该用户名已被使用。"
    else:
        user = db.execute("SELECT users.*, revision FROM users LEFT JOIN recovery "
                          "ON users.id=recovery.user_id WHERE username=?", (username,)).fetchone()
        if not user or not check_password_hash(user["password_hash"], password):
            return "用户名或密码不正确。"
        user_id = user["id"]
        revision = user["revision"] or 0
    session.clear()
    session["user_id"] = user_id
    session["revision"] = revision
    return None


def update_account(db, user_id, action):
    platform = request.form.get("platform", "").strip()
    if platform == "custom":
        platform = request.form.get("custom_platform", "").strip()
    platform = next((name for name in PLATFORMS if name.casefold() == platform.casefold()), platform)
    if not 1 <= len(platform) <= 40:
        return "请输入平台名称。"
    handle = request.form.get("handle", "").strip()
    patterns = {"Codeforces": r"[A-Za-z0-9_.-]{1,64}", "洛谷": r"[0-9]{1,15}",
                "AtCoder": r"[A-Za-z0-9_]{1,64}"}
    if action != "remove" and not re.fullmatch(patterns.get(platform, r"[^\s]{1,64}"), handle):
        return "账号格式不正确。洛谷请填写数字 UID，其他平台请填写用户名。"
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT handle FROM oj_accounts WHERE user_id=? AND platform=?",
                         (user_id, platform)).fetchone()
        if old:
            db.execute("INSERT OR IGNORE INTO previous_handles VALUES (?,?)",
                       (user_id, recovery_digest(user_id, "handle", old[0])))
        if action == "remove":
            db.execute("DELETE FROM oj_accounts WHERE user_id=? AND platform=?", (user_id, platform))
            return None
        db.execute("""
            INSERT INTO oj_accounts VALUES (?, ?, ?)
            ON CONFLICT(user_id, platform) DO UPDATE SET handle=excluded.handle
        """, (user_id, platform, handle))
    return None
CF_API = "https://codeforces.com/api"

# 建议入门分只用于安排学习次序，题目难度取 Codeforces 的实际评分。
TOPICS = {
    "sortings": ("排序", 800), "brute force": ("枚举", 800),
    "greedy": ("贪心", 900), "two pointers": ("双指针", 1100),
    "binary search": ("二分查找", 1200), "number theory": ("数论", 1300),
    "dfs and similar": ("深度优先搜索", 1400), "dp": ("动态规划", 1400),
    "dsu": ("并查集", 1500), "graphs": ("图论", 1500),
    "trees": ("树上算法", 1600), "shortest paths": ("最短路", 1700),
    "data structures": ("数据结构", 1700), "combinatorics": ("组合计数", 1700),
    "string suffix structures": ("后缀结构", 2200), "flows": ("网络流", 2300),
    "fft": ("快速傅里叶变换", 2400),
}
catalog_cache = (0, [])


def problem_catalog():
    global catalog_cache
    timestamp, problems = catalog_cache
    if time.monotonic() - timestamp > 3600 or not problems:
        try:
            refreshed = cf_get("problemset.problems")["problems"]
        except (ValueError, KeyError, requests.RequestException):
            return problems
        catalog_cache = time.monotonic(), refreshed
        return refreshed
    return problems


def recommend(info, submissions, solved, study_tags, luogu, luogu_index, level_counts):
    seen_cf = set()
    pending_cf = {}
    for sub in submissions:
        problem = sub["problem"]
        key = problem.get("contestId"), problem.get("index")
        seen_cf.add(key)
        if key not in solved and sub.get("verdict") in {
            "WRONG_ANSWER", "TIME_LIMIT_EXCEEDED", "MEMORY_LIMIT_EXCEEDED", "RUNTIME_ERROR", "PARTIAL"
        }:
            pending_cf[key] = problem

    passed_luogu = {p["pid"] for p in luogu.get("passed") or [] if p.get("pid")}
    pending_luogu = {
        p["pid"] for p in luogu.get("submitted") or []
        if p.get("pid") and p["pid"] not in passed_luogu
    }
    seen_luogu = passed_luogu | pending_luogu
    passed_mirrors = {mirror_key(pid) for pid in passed_luogu}
    pending = Counter()
    for key, problem in pending_cf.items():
        if key not in passed_mirrors:
            pending.update({CF_TAG_NAMES.get(tag, tag) for tag in problem.get("tags", [])})
    for pid in pending_luogu:
        key = mirror_key(pid)
        if key not in solved and key not in pending_cf:
            pending.update(luogu_algorithm_tags(luogu_index.get(pid)))

    baseline = sorted(level_counts.elements())
    level = info.get("rating") or (round(median(baseline) / 100) * 100 if baseline else 800)
    topics = {label: difficulty for label, difficulty in TOPICS.values()}
    topics.update({tag: 1000 for tag in ("模拟", "递推", "搜索", "字符串", "数学")})
    weak = sorted((tag for tag in topics if pending[tag]), key=lambda tag: (
        -pending[tag] / (study_tags[tag] + pending[tag] + 3), -pending[tag], tag))[:2]
    learn = sorted((tag for tag in topics if tag not in weak and topics[tag] <= level + 200),
                   key=lambda tag: (study_tags[tag], abs(topics[tag] - level), tag))[:2]

    cf_catalog = problem_catalog() if info else []
    available = []
    seen_mirrors = {mirror_key(pid) for pid in seen_luogu}
    for p in cf_catalog:
        contest, index = p.get("contestId"), p.get("index")
        key = contest, index
        if (contest and index and p.get("rating") and key not in seen_cf and
                key not in seen_mirrors and "*special" not in p.get("tags", [])):
            available.append((dict(name=p["name"], rating=p["rating"], code=f"{contest}{index}",
                                   platform="Codeforces", url=f"https://codeforces.com/problemset/problem/{contest}/{index}"),
                              {CF_TAG_NAMES.get(tag, tag) for tag in p.get("tags", [])}))
    if luogu:
        for pid, p in luogu_index.items():
            if not isinstance(p, dict) or pid in seen_luogu or not re.fullmatch(r"[PB]\d+", pid):
                continue
            score = LUOGU_SCORES.get(p.get("difficulty"))
            if score and p.get("title"):
                available.append((dict(name=p["title"], rating=score, code=pid,
                                       platform="洛谷", url=f"https://www.luogu.com.cn/problem/{pid}"),
                                  luogu_algorithm_tags(p)))

    picks = []
    chosen = set()
    for tag in weak + learn:
        target = max(800, level - 100 if tag in weak else level)
        for platform in ("Codeforces", "洛谷"):
            matches = (p for p, labels in available
                       if p["platform"] == platform and tag in labels
                       and target - 300 <= p["rating"] <= target + 200
                       and (platform, p["code"]) not in chosen)
            p = min(matches, key=lambda p: (abs(p["rating"] - target), p["code"]), default=None)
            if p:
                chosen.add((platform, p["code"]))
                picks.append(dict(p, topic=tag, reason="巩固" if tag in weak else "拓展"))
    def topic_details(keys):
        return [dict(name=tag, solved=study_tags[tag], pending=pending[tag]) for tag in keys]
    return dict(learn=topic_details(learn), strengthen=topic_details(weak), problems=picks,
                catalogAvailable=bool(cf_catalog or luogu_index), level=level)

def cf_get(method, **params):
    resp = requests.get(f"{CF_API}/{method}", params=params, timeout=15)
    data = resp.json()
    if data.get("status") != "OK":
        raise ValueError(data.get("comment", "Codeforces API 请求失败"))
    return data["result"]


def public_json(url, **kwargs):
    response = requests.get(url, timeout=(4, 8), **kwargs)
    response.raise_for_status()
    return response.json()


LUOGU_HEADERS = {"X-Lentille-Request": "content-only", "Accept": "application/json",
                 "User-Agent": "OJProfile/1.0 (public user statistics)"}
CHINA_TIME = timezone(timedelta(hours=8))


@lru_cache(maxsize=128)
def luogu_profile(handle, _time_bucket):
    return public_json(PLATFORMS["洛谷"] + quote(handle, safe=""),
                       headers=LUOGU_HEADERS)["data"]


def recent_monthly(submissions, profile, today):
    start = today - timedelta(days=180)
    days = [start + timedelta(days=offset) for offset in range(180)]
    labels = list(dict.fromkeys(day.strftime("%Y-%m") for day in days))
    daily_cf = set()
    for sub in submissions:
        if sub.get("verdict") != "OK":
            continue
        day = datetime.fromtimestamp(sub["creationTimeSeconds"], CHINA_TIME).date()
        if start <= day < today:
            p = sub["problem"]
            daily_cf.add((day, p.get("contestId"), p.get("index"), p.get("name")))
    cf_counts = Counter(day.strftime("%Y-%m") for day, *_ in daily_cf)
    public_daily = profile.get("dailyCounts") if profile is not None else None
    luogu_counts = Counter()
    if isinstance(public_daily, dict):
        for day in days:
            value = public_daily.get(day.isoformat())
            if isinstance(value, list) and value and isinstance(value[0], int):
                luogu_counts[day.strftime("%Y-%m")] += value[0]
    return {"labels": labels, "codeforces": [cf_counts[label] for label in labels],
            "luogu": [luogu_counts[label] for label in labels] if isinstance(public_daily, dict) else None,
            "start": start.isoformat(), "end": (today - timedelta(days=1)).isoformat()}


def problem_outcomes(info, submissions, solved, luogu):
    result = []
    if info:
        attempted = {(sub["problem"].get("contestId"), sub["problem"].get("index"))
                     for sub in submissions}
        result.append({"platform": "Codeforces", "passed": len(solved),
                       "pending": len(attempted - solved.keys())})
    if luogu:
        user = luogu["user"]
        passed, attempted = user.get("passedProblemCount"), user.get("submittedProblemCount")
        if isinstance(passed, int) and isinstance(attempted, int) and attempted >= passed:
            result.append({"platform": "洛谷", "passed": passed, "pending": attempted - passed})
        elif isinstance(luogu.get("passed"), list) and isinstance(luogu.get("submitted"), list):
            passed_ids = {p["pid"] for p in luogu["passed"] if p.get("pid")}
            pending_ids = {p["pid"] for p in luogu["submitted"] if p.get("pid")} - passed_ids
            result.append({"platform": "洛谷", "passed": len(passed_ids), "pending": len(pending_ids)})
    return result


LUOGU_SCORES = {1: 800, 2: 1000, 3: 1300, 4: 1600,
                5: 1900, 6: 2200, 7: 2600, 8: 3000}
CF_TAG_NAMES = {tag: label for tag, (label, _) in TOPICS.items()} | {
    "implementation": "模拟", "math": "数学", "strings": "字符串",
    "geometry": "计算几何", "games": "博弈论", "bitmasks": "位运算",
    "divide and conquer": "分治", "hashing": "哈希",
    "constructive algorithms": "构造", "probabilities": "概率",
}
LUOGU_TAG_NAMES = {"动态规划 DP": "动态规划", "暴力枚举": "枚举",
                   "二分": "二分查找", "并查集 DSU": "并查集"}


def mirror_key(pid):
    match = re.fullmatch(r"CF(\d+)([A-Z][A-Z0-9]*)", pid)
    return (int(match[1]), match[2]) if match else None


def luogu_algorithm_tags(entry):
    labels = entry.get("tags", []) if isinstance(entry, dict) else entry or []
    return {LUOGU_TAG_NAMES.get(tag, tag) for tag in labels}


@lru_cache(maxsize=1)
def read_luogu_tags(path, _modified):
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=128)
def luogu_practice(handle, _time_bucket):
    return public_json(
        PLATFORMS["洛谷"] + quote(handle, safe="") + "/practice",
        headers=LUOGU_HEADERS,
    )["data"]


def luogu_tag_index():
    path = Path(app.root_path) / "luogu-tags.json"
    try:
        return read_luogu_tags(path, path.stat().st_mtime_ns)
    except (OSError, ValueError):
        return {}


def summarize_luogu(data, solved, tag_index):
    problems = {p["pid"]: p for p in data.get("passed") or [] if p.get("pid")}
    counts = Counter()
    tags = Counter()
    indexed = 0
    duplicates = 0
    for pid, problem in problems.items():
        if mirror_key(pid) in solved:
            duplicates += 1
            continue
        score = LUOGU_SCORES.get(problem.get("difficulty"))
        if score is not None:
            counts[score] += 1
        if pid in tag_index:
            indexed += 1
            tags.update(luogu_algorithm_tags(tag_index[pid]))
    total = data["user"].get("passedProblemCount")
    known = max(total, len(problems)) if isinstance(total, int) else (
        len(problems) if isinstance(data.get("passed"), list) else None
    )
    return (known - duplicates if known is not None else None), counts, tags, indexed


@lru_cache(maxsize=512)
def oj_stats(platform, handle, _time_bucket):
    if platform == "洛谷":
        profile = luogu_profile(handle, _time_bucket)["user"]
        metrics = [["通过题数", profile.get("passedProblemCount")],
                   ["提交过的题数", profile.get("submittedProblemCount")]]
        return {
            "username": profile["name"],
            "metrics": metrics,
            "note": "该账号的公开主页未提供部分或全部统计。" if any(
                value is None for _, value in metrics
            ) else "",
        }

    history = public_json(PLATFORMS[platform] + quote(handle, safe="") + "/history/json")
    ratings = [match["NewRating"] for match in history if match["IsRated"]]
    metrics = [["当前算法 Rating", ratings[-1] if ratings else None],
               ["最高算法 Rating", max(ratings, default=None)],
               ["计分比赛场次", len(ratings)]]
    note = "通过题数来自 AtCoder Problems，可能有同步延迟。"
    try:
        accepted = public_json(
            "https://kenkoooo.com/atcoder/atcoder-api/v3/user/ac_rank",
            params={"user": handle},
        )["count"]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        accepted = None
        note = "AtCoder Problems 暂未返回通过题数，比赛数据来自 AtCoder。"
    metrics.insert(0, ["通过题数", accepted])
    return {"username": handle, "metrics": metrics, "note": note}


@app.get("/api/oj-stats/<platform>")
def platform_stats(platform):
    user_id = session.get("user_id")
    if not user_id:
        return jsonify(error="请先登录"), 401
    name = {"luogu": "洛谷", "atcoder": "AtCoder"}.get(platform)
    if name is None:
        abort(404)
    row = database().execute(
        "SELECT handle FROM oj_accounts WHERE user_id=? AND platform=?", (user_id, name),
    ).fetchone()
    if row is None:
        return jsonify(error="请先保存平台账号。"), 404
    try:
        return jsonify(oj_stats(name, row["handle"], int(time.time()) // 300))
    except requests.HTTPError as exc:
        status = exc.response.status_code
        if status == 404:
            return jsonify(error="没有找到这个账号，请检查保存的用户名或 UID。"), 404
        if status in {401, 403, 418, 429, 451}:
            return jsonify(error=f"{name} 暂未向本服务器提供公开统计。可从上方打开平台个人主页。"), 502
        return jsonify(error=f"{name} 暂时无法查询，请稍后重试。"), 502
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return jsonify(error=f"{name} 暂时无法查询，请稍后重试。"), 502


@app.route("/", methods=["GET", "POST"])
def index():
    csrf = session.setdefault("csrf", secrets.token_urlsafe(32))
    db = database()
    user_id = session.get("user_id")
    user = db.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
    action = request.form.get("action") if request.method == "POST" else None
    code = None
    error = None
    status = 200
    if request.method == "POST":
        if not secrets.compare_digest(csrf.encode(), request.form.get("csrf", "").encode()):
            app.logger.info("Form rejected because the session token did not match")
            error = "页面状态已更新。请重新填写并提交。"
            status = 400
        elif not user and action in {"login", "register", "reset"}:
            error = authenticate(db, action)
        elif user and action == "issue_code":
            error, code = issue_code(db, user_id)
        elif user and action == "logout":
            session.clear()
        elif user and action in {"save", "remove"}:
            error = update_account(db, user_id, action)
        else:
            error = "当前登录状态已变化，请在此页重试。"
            status = 400
        if error is None and not code:
            return redirect("./", code=303)
    if not user:
        return render_template("login.html", csrf=csrf, error=error,
                               reset=action == "reset" or request.args.get("mode") == "reset",
                               reset_done=session.pop("reset_done", False),
                               register=action == "register" or request.args.get("mode") == "register"), status
    mode = request.args.get("mode")
    if request.method == "GET" and mode in {"life", "solution"}:
        return render_template("notebook.html", mode=mode, username=user["username"], csrf=csrf)
    accounts = [dict(row) for row in db.execute(
        "SELECT platform, handle FROM oj_accounts WHERE user_id=? ORDER BY platform", (user_id,))]
    for account in accounts:
        base = PLATFORMS.get(account["platform"])
        account["url"] = base + quote(account["handle"], safe="") if base else None
    has_code = db.execute("SELECT 1 FROM recovery WHERE user_id=? AND code_hash IS NOT NULL",
                          (user_id,)).fetchone()
    if action == "issue_code" or request.args.get("mode") == "recovery":
        return render_template("login.html", csrf=csrf, error=error, manage=True, accounts=accounts,
                               username=user["username"], recovery_code=code, has_code=has_code), status
    return render_template("index.html", csrf=csrf, error=error, username=user["username"],
                           counts=entry_counts(db, user_id),
                           has_code=has_code,
                           platforms=PLATFORMS, accounts=accounts,
                           show_tips=all((Path(app.static_folder) / "tips" / file).is_file()
                                         for file in ("wechat.jpg", "alipay.jpg")),
                           has_analysis=any(row["platform"] in {"Codeforces", "洛谷"} for row in accounts)), status


@app.route("/api/analyze")
def analyze():
    user_id = session.get("user_id")
    if not user_id:
        return jsonify(error="请先登录"), 401
    accounts = dict(database().execute(
        "SELECT platform, handle FROM oj_accounts WHERE user_id=? AND platform IN ('Codeforces', '洛谷')",
        (user_id,)).fetchall())
    if not accounts:
        return jsonify(error="请先保存 Codeforces 或洛谷账号。"), 400
    info, submissions, notices = {}, [], []
    if handle := accounts.get("Codeforces"):
        try:
            user_info = cf_get("user.info", handles=handle)[0]
            submissions = cf_get("user.status", handle=handle)
            info = user_info
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            notices.append("Codeforces 查询失败，请检查用户名或稍后重试。")

    solved = {}          # 按 (比赛ID, 题号) 去重，同一道题只算一次
    ratings = Counter()  # 难度分布
    monthly = Counter()  # 每月首次通过的题数
    verdicts = Counter() # 提交结果统计

    # 反转列表，从最早的提交开始遍历，这样记录的是首次通过时间
    for sub in reversed(submissions):
        verdicts[sub.get("verdict", "UNKNOWN")] += 1
        if sub.get("verdict") != "OK":
            continue

        prob = sub["problem"]
        key = (prob.get("contestId"), prob.get("index"))
        if key in solved:
            continue
        solved[key] = prob

        if "rating" in prob:
            ratings[prob["rating"]] += 1
        month = time.strftime("%Y-%m", time.localtime(sub["creationTimeSeconds"]))
        monthly[month] += 1

    luogu_total, luogu_ratings, luogu_name = None, Counter(), None
    luogu_tags, luogu_tag_coverage = Counter(), None
    luogu, index = {}, {}
    if uid := accounts.get("洛谷"):
        try:
            data = luogu_practice(uid, int(time.time()) // 300)
            index = luogu_tag_index()
            luogu_total, luogu_ratings, luogu_tags, indexed = summarize_luogu(data, solved, index)
            luogu_name = data["user"]["name"]
            luogu = data
            if luogu_total is not None:
                luogu_tag_coverage = [indexed, luogu_total]
            if luogu_total is None or (luogu_total and not data.get("passed")):
                notices.append("洛谷未公开完整通过题单，难度分布仅使用可读取的题目。")
        except (requests.RequestException, ValueError, KeyError, TypeError):
            notices.append("洛谷题单暂时无法读取，请检查 UID 或稍后重试。")
    combined = ratings + luogu_ratings
    cf_tags = Counter()
    for problem in solved.values():
        cf_tags.update({CF_TAG_NAMES.get(tag, tag) for tag in problem.get("tags", [])
                        if not tag.startswith("*")})
    total = len(solved) + (luogu_total or 0)
    trend = None
    if uid := accounts.get("洛谷"):
        try:
            profile = luogu_profile(uid, int(time.time()) // 300)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            profile = None
        trend = recent_monthly(submissions, profile, datetime.now(CHINA_TIME).date())
    return jsonify({
        "handle": " · ".join(filter(None, [
            f"Codeforces {info['handle']}" if info else None,
            f"洛谷 {luogu_name}" if luogu_name else None,
        ])),
        "hasCodeforces": bool(info),
        "notices": notices,
        "rating": info.get("rating"),
        "maxRating": info.get("maxRating"),
        "rank": info.get("rank"),
        "maxRank": info.get("maxRank"),
        "solvedCount": total if info or luogu_total is not None else None,
        "tags": [[tag, cf_tags[tag], luogu_tags[tag]] for tag, _ in (cf_tags + luogu_tags).most_common()],
        "luoguTagCoverage": luogu_tag_coverage,
        "ratings": [[score, ratings[score], luogu_ratings[score]] for score in sorted(combined)],
        "ratedCount": combined.total(),
        "averageDifficulty": round(sum(score * count for score, count in combined.items()) / combined.total())
        if combined else None,
        "monthly": sorted(monthly.items()),
        "recentMonthly": trend,
        "problemOutcomes": problem_outcomes(info, submissions, solved, luogu),
        "hasLuoguAccount": "洛谷" in accounts,
        "verdicts": verdicts.most_common(),
        "recommendations": recommend(info, submissions, solved, cf_tags + luogu_tags,
                                     luogu, index, combined) if info or luogu else None,
    })


if __name__ == "__main__":
    app.config.update(LOCAL_DEVELOPMENT=True, SESSION_COOKIE_SECURE=False,
                      SECRET_KEY=app.secret_key or secrets.token_hex(32))
    app.run()
