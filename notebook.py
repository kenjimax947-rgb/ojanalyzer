"""Private journal and solution notes, scoped to the signed-in user."""
import json
import re
import secrets
from datetime import date
from urllib.parse import urlsplit

from flask import Blueprint, jsonify, request, session
from werkzeug.exceptions import RequestEntityTooLarge

SCHEMA = """
CREATE TABLE IF NOT EXISTS notebook_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('life','solution')),
    title TEXT NOT NULL, body TEXT NOT NULL, date TEXT NOT NULL,
    tags TEXT NOT NULL, mood TEXT NOT NULL, platform TEXT NOT NULL, url TEXT NOT NULL,
    pinned INTEGER NOT NULL, review INTEGER NOT NULL, version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS notebook_order ON notebook_entries(user_id, pinned DESC, date DESC, id DESC);
CREATE INDEX IF NOT EXISTS notebook_kind ON notebook_entries(user_id, kind, pinned DESC, date DESC, id DESC);
"""
FIELDS = "kind,title,body,date,tags,mood,platform,url,pinned,review"
COLUMNS = "id,version," + FIELDS
SUMMARY = COLUMNS.replace(",body,", ",substr(body,1,140) AS preview,")
ORDER = " ORDER BY pinned DESC, date DESC, id DESC"
PAGE_SIZE = 12


class InvalidEntry(ValueError):
    pass


def clean(value, label, limit, required=False):
    if not isinstance(value, str) or "\x00" in value or re.search(r"[\ud800-\udfff]", value):
        raise InvalidEntry(f"{label}格式有误")
    value = value.strip()
    if required and not value:
        raise InvalidEntry(f"请填写{label}")
    if len(value) > limit:
        raise InvalidEntry(f"{label}不能超过 {limit} 个字符")
    return value


def valid_date(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise InvalidEntry("日期格式应为有效的 YYYY-MM-DD")


def valid_url(value):
    url = clean(value, "链接", 2048)
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                and not re.search(r"[\s\x00-\x1f\x7f\\]", url)
                and "%" not in parts.netloc and parts.port != 0
                and not parts.netloc.endswith(":")
                and ("]" not in parts.netloc or re.fullmatch(r"\[[^]]+\](?::[0-9]+)?", parts.netloc))):
            parts.hostname.encode("idna")
            return url
    except ValueError:
        pass
    raise InvalidEntry("请填写有效的 http 或 https 链接")


def validate(data):
    kind = data.get("kind")
    if kind not in ("life", "solution"):
        raise InvalidEntry("记录类型有误")
    title = clean(data.get("title"), "标题", 120, True)
    body = data.get("body")
    clean(body, "正文", 30000, True)
    if len(body) > 30000:
        raise InvalidEntry("正文不能超过 30000 个字符")
    tags = data.get("tags", [])
    if not isinstance(tags, list) or len(tags) > 8:
        raise InvalidEntry("请提供最多 8 个标签")
    tags = list(dict.fromkeys(clean(tag, "标签", 24, True) for tag in tags))
    mood = clean(data.get("mood", ""), "心情", 12)
    platform = clean(data.get("platform", ""), "平台", 40)
    pinned, review = data.get("pinned", False), data.get("review", False)
    if not isinstance(pinned, bool) or not isinstance(review, bool):
        raise InvalidEntry("置顶和待复习必须为布尔值")
    return (kind, title, body, valid_date(data.get("date")), json.dumps(tags, ensure_ascii=False),
            mood, platform, valid_url(data.get("url", "")), pinned, review and kind == "solution")


def serialize(row):
    item = dict(row)
    item["tags"] = json.loads(item["tags"])
    for field in ("review", "pinned"):
        item[field] = bool(item[field])
    return item


def listing(db, uid):
    args = request.form if request.method == "POST" else request.args
    kind, month, day = (args.get(field, "") for field in ("kind", "month", "date"))
    if kind not in ("", "life", "solution"):
        raise InvalidEntry("记录类型有误")
    page = args.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", page):
        raise InvalidEntry("页码有误")
    page = int(page)
    where, params = " WHERE user_id=?", [uid]
    if kind:
        where += " AND kind=?"
        params.append(kind)
    tags = [r[0] for r in db.execute(
        "SELECT DISTINCT t.value FROM notebook_entries, json_each(tags) t" + where + " ORDER BY t.value",
        params)]
    q = clean(args.get("q", ""), "搜索词", 300)
    if q:
        where += """ AND (instr(lower(title),lower(?)) OR instr(lower(body),lower(?))
                 OR instr(lower(url),lower(?)) OR instr(lower(platform),lower(?))
                 OR instr(lower(mood),lower(?))
                 OR EXISTS (SELECT 1 FROM json_each(tags) WHERE instr(lower(value),lower(?))))"""
        params.extend([q] * 6)
    tag = clean(args.get("tag", ""), "标签", 24)
    if tag:
        where += " AND EXISTS (SELECT 1 FROM json_each(tags) WHERE value=?)"
        params.append(tag)
    for flag in ("review", "pinned"):
        if args.get(flag) == "1":
            where += f" AND {flag}=1"
    days = dict(db.execute("SELECT date,count(*) FROM notebook_entries" + where + " GROUP BY date", params))
    if month:
        valid_date(month + "-01")
        where += " AND date LIKE ?"
        params.append(month + "-%")
    if day:
        where += " AND date=?"
        params.append(valid_date(day))
    total = db.execute("SELECT count(*) FROM notebook_entries" + where, params).fetchone()[0]
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = db.execute(f"SELECT {SUMMARY} FROM notebook_entries" + where + ORDER + " LIMIT ? OFFSET ?",
                      params + [PAGE_SIZE, (page - 1) * PAGE_SIZE])
    return jsonify(entries=[serialize(r) for r in rows], total=total, page=page, pages=pages,
                   counts=entry_counts(db, uid), tags=tags, days=days)


def entry_counts(db, uid):
    return dict(db.execute("""SELECT count(*) FILTER (WHERE kind='life') life,
        count(*) FILTER (WHERE kind='solution') solution, count(*) FILTER (WHERE review=1) review
        FROM notebook_entries WHERE user_id=?""", (uid,)).fetchone())


def register_notebook(app, database):
    api = Blueprint("notebook", __name__, url_prefix="/api/entries")

    @api.before_request
    def authorize():
        request.max_content_length = 256 * 1024
        uid = session.get("user_id")
        if not uid or not database().execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
            return jsonify(error="请先登录"), 401
        # An old tab must not load or export another login's private notes.
        token = session.get("csrf")
        if not token or not secrets.compare_digest(
                token.encode(), request.headers.get("X-CSRF-Token", "").encode()):
            return jsonify(error="登录状态已改变，请先复制未保存的内容，再刷新页面。"), 403

    @api.errorhandler(RequestEntityTooLarge)
    def too_large(_error):
        return jsonify(error="请求不能超过 256 KB"), 413

    @api.errorhandler(InvalidEntry)
    def invalid(error):
        return jsonify(error=str(error)), 400

    @api.get("")
    @api.post("/search")
    def index():
        db = database()
        with db:
            db.execute("BEGIN")
            return listing(db, session["user_id"])

    @api.get("/export")
    def export():
        rows = database().execute(f"SELECT {COLUMNS} FROM notebook_entries WHERE user_id=?" + ORDER,
                                  (session["user_id"],))
        response = jsonify(entries=[serialize(r) for r in rows])
        response.headers["Content-Disposition"] = 'attachment; filename="notebook.json"'
        response.headers["Cache-Control"] = "private, no-store"
        return response

    def payload():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise InvalidEntry("请提交有效的 JSON 对象")
        return data

    @api.post("")
    def create():
        values = validate(payload())
        db = database()
        with db:
            row = db.execute(f"""INSERT INTO notebook_entries (user_id,{FIELDS})
                VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING {COLUMNS}""", (session["user_id"], *values)).fetchone()
        return jsonify(entry=serialize(row)), 201

    @api.route("/<int:entry_id>", methods=["GET", "PUT", "DELETE"])
    def detail(entry_id):
        db = database()
        key = (session["user_id"], entry_id)
        row = None
        if entry_id <= 2**63 - 1:
            row = db.execute(f"SELECT {COLUMNS} FROM notebook_entries WHERE user_id=? AND id=?", key).fetchone()
        if not row:
            return jsonify(error="记录不存在"), 404
        if request.method in ("GET", "HEAD"):
            return jsonify(entry=serialize(row))
        data = payload()
        version = data.get("version")
        if type(version) is not int or not 1 <= version <= 2**63 - 1:
            raise InvalidEntry("请提供有效的版本号")
        with db:
            condition = " WHERE user_id=? AND id=? AND version=?"
            if request.method == "DELETE":
                if db.execute("DELETE FROM notebook_entries" + condition, (*key, version)).rowcount:
                    return jsonify(ok=True)
            else:
                fields = ",".join(field + "=?" for field in FIELDS.split(","))
                updated = db.execute(f"UPDATE notebook_entries SET {fields},version=version+1" +
                                     condition + f" RETURNING {COLUMNS}",
                                     (*validate(data), *key, version)).fetchone()
                if updated:
                    return jsonify(entry=serialize(updated))
        return jsonify(error="记录已有变动，请刷新后重试"), 409

    app.register_blueprint(api)
