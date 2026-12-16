import tempfile
import unittest
from pathlib import Path

from app import app, database

API = "/api/entries"
TOKEN = {"X-CSRF-Token": "test-token"}
NOTE = dict(kind="solution", title="例题", body="  **思路**\n100%_literal", date="2024-02-29",
            tags=["DP", '双"指针'], mood="", platform="洛谷", url="https://example.org/abc",
            pinned=False, review=True)


class NotebookTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(app.config.update, app.config.copy())
        app.config.update(TESTING=True, SECRET_KEY="test", SESSION_COOKIE_SECURE=False,
                          DATABASE=str(Path(folder.name) / "test.db"))
        with app.app_context():
            with database() as db:
                db.executemany("INSERT INTO users VALUES (?,?,'')", [(1, "A"), (2, "B")])
        self.owner, self.other = app.test_client(), app.test_client()
        for i, client in enumerate([self.owner, self.other], 1):
            with client.session_transaction() as s:
                s.update(user_id=i, csrf="test-token")

    def create(self, **changes):
        res = self.owner.post(API, json=NOTE | changes, headers=TOKEN)
        self.assertEqual(res.status_code, 201, res.data[:150])
        return res.json["entry"]

    def test_privacy(self):
        path = API + "/" + str(self.create()["id"])
        for route in (API, path, API + "/export"):
            self.assertEqual(app.test_client().get(route).status_code, 401)
        for method in ("get", "put", "delete"):
            response = getattr(self.other, method)(path, headers=TOKEN, json={"version": 1})
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.other.get(API, headers=TOKEN).json["tags"], [])
        self.assertEqual(self.other.get(API + "/export", headers=TOKEN).json["entries"], [])
        for method, route in (("post", API), ("put", path), ("delete", path)):
            self.assertEqual(getattr(self.owner, method)(route, json=NOTE).status_code, 403)
        self.assertEqual(self.owner.post(API, json=NOTE, headers={"X-CSRF-Token": "bad"}).status_code, 403)

    def test_old_tab_after_login_change(self):
        self.create()
        with self.owner.session_transaction() as s:
            s.update(user_id=2, csrf="another-session")
        for route in (API, API + "/1", API + "/export"):
            self.assertEqual(self.owner.get(route, headers=TOKEN).status_code, 403)
        self.assertEqual(self.owner.post(API + "/search", headers=TOKEN).status_code, 403)

    def test_versions(self):
        item = self.create()
        self.assertEqual(item, NOTE | dict(id=1, version=1))
        path = API + "/1"
        for version in (None, True, 1.0, "1"):
            self.assertEqual(self.owner.delete(path, headers=TOKEN, json=dict(version=version)).status_code, 400)
        updated = self.owner.put(path, json=item | dict(title="新标题"), headers=TOKEN).json["entry"]
        self.assertEqual(updated["version"], 2)
        for method in ("put", "delete"):
            self.assertEqual(getattr(self.owner, method)(path, json=item, headers=TOKEN).status_code, 409)
        self.assertEqual(self.owner.get(path, headers=TOKEN).json["entry"], updated)
        export = self.owner.get(API + "/export", headers=TOKEN)
        self.assertIn("attachment", export.headers["Content-Disposition"])
        self.assertIn("no-store", export.headers["Cache-Control"])
        self.assertEqual(export.json, {"entries": [updated]})
        self.assertEqual(self.owner.delete(path, json={"version": 2}, headers=TOKEN).json, {"ok": True})
        self.assertEqual(self.owner.get(path, headers=TOKEN).status_code, 404)

    def test_filters(self):
        self.create(pinned=True)
        self.create(date="2025-01-02", tags=["B"])
        self.create(kind="life", tags=["旅行"], review=False)
        def query(**kw):
            result = self.owner.post(API + "/search", data=kw, headers=TOKEN)
            self.assertEqual(result.status_code, 200)
            return result.json
        result = query(kind="solution", month="2025-01")
        self.assertEqual(result["days"], {"2024-02-29": 1, "2025-01-02": 1})
        self.assertEqual(result["counts"], dict(life=1, solution=2, review=2))
        self.assertEqual(result["tags"], ["B", "DP", '双"指针'])
        self.assertEqual(result["total"], 1)
        self.assertNotIn("body", result["entries"][0])
        self.assertIn("preview", result["entries"][0])
        for q in ('双"指针', "example.ORG", "思路", "%_lit", "dp"):
            self.assertEqual(query(q=q, pinned=1, review=1, tag="DP")["total"], 1)
        self.assertEqual(query(q="%%")["total"], 0)
        self.assertEqual(query(tag="D")["total"], 0)
        self.assertEqual(query(date="2024-02-29")["total"], 2)
        for _ in range(10):
            self.create()
        self.assertEqual(query()["entries"][0]["id"], 1)
        self.assertEqual(len(query(page=2)["entries"]), 1)

    def test_limits(self):
        self.create(body="中" * 30000)
        self.assertEqual(self.owner.post(API, json=dict(body="x"*262144), headers=TOKEN).status_code, 413)
        self.assertEqual(self.owner.post("/", data={"field": "x"*9000}).status_code, 413)
        for change in [dict(body=" "), dict(body="x"*30001), dict(tags=["a"]*9), dict(tags=[2]),
                       dict(date="2025-02-29"), dict(title=""), dict(pinned=1), dict(kind="other"),
                       dict(title="\ud800"), dict(url="https://bad:99999")]:
            self.assertEqual(self.owner.post(API, json=NOTE | change, headers=TOKEN).status_code, 400)
        for url in ["javascript:alert(1)", "http://", "//host", "http://a b", "https://a@host"]:
            self.assertEqual(self.owner.post(API, json=NOTE | dict(url=url), headers=TOKEN).status_code, 400)
        for q in ["month=2024-13", "page=-1", "date=20240229", "kind=oops"]:
            self.assertEqual(self.owner.get(API + "?" + q, headers=TOKEN).status_code, 400)


if __name__ == "__main__":
    unittest.main()
