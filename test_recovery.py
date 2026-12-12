import re
import tempfile
import unittest
from pathlib import Path

from app import app


class RecoveryTest(unittest.TestCase):
    def test_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            old = app.config.copy()
            self.addCleanup(app.config.update, old)
            app.config.update(TESTING=True, SECRET_KEY="testing", SESSION_COOKIE_SECURE=False,
                              DATABASE=str(Path(folder) / "test.sqlite3"))
            owner, guest = app.test_client(), app.test_client()

            def post(client, action, **fields):
                csrf = re.search(rb'name="csrf" value="([^"]+)"', client.get("/").data)[1].decode()
                return client.post("/", data=dict(csrf=csrf, action=action, **fields))

            login = dict(username="Tester", password="previous123")
            self.assertEqual(post(owner, "register", **login).status_code, 303)
            post(owner, "save", platform="洛谷", handle="123456")
            self.assertNotIn(b"<code>", post(owner, "issue_code", password="wrong").data)
            def generate():
                return re.search(rb"<code>([^<]+)", post(owner, "issue_code", **login).data)[1].decode()
            first, code = generate(), generate()
            self.assertNotIn(code.encode(), owner.get("/?mode=recovery").data)
            post(owner, "save", platform="洛谷", handle="789")
            post(owner, "remove", platform="洛谷")
            reset = dict(username="tester", answer="123456", code=code,
                         password="replacement1", confirm="replacement1")
            self.assertEqual(guest.post("/", data=dict(action="reset", **reset)).status_code, 400)
            for bad in (dict(code=first), dict(answer="incorrect"), dict(confirm="abc"), dict(code="")):
                self.assertNotEqual(post(guest, "reset", **(reset | bad)).status_code, 303)
            self.assertEqual(post(guest, "reset", **reset).status_code, 303)
            self.assertEqual(owner.get("/api/analyze").status_code, 401)
            self.assertNotEqual(post(guest, "reset", **reset).status_code, 303)
            self.assertNotEqual(post(guest, "login", **login).status_code, 303)
            self.assertEqual(post(guest, "login", username="tester", password=reset["password"]).status_code, 303)
            self.assertIn(b"logout", guest.get("/").data)


if __name__ == "__main__":
    unittest.main()
