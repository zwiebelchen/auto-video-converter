import time

from fastapi.testclient import TestClient

from avc.main import create_app

from .conftest import make_video


def poll(client, aid):
    for _ in range(200):
        a = client.get(f"/api/activities/{aid}").json()
        if a["status"] != "running":
            return a
        time.sleep(0.1)
    raise TimeoutError


def test_api_flow(lib, tmp_path):
    make_video(lib / "m" / "a.mp4")
    app = create_app(str(tmp_path / "api.sqlite3"))
    with TestClient(app) as c:
        profiles = c.get("/api/profiles").json()
        assert len(profiles) == 4
        # ungültiges Profil
        r = c.post("/api/profiles", json={"name": "bad"})
        assert r.status_code == 400 and "Suffix" in r.json()["detail"]
        r = c.post("/api/profiles", json={"name": "fast", "suffix": ".h", "preset": "ultrafast"})
        assert r.status_code == 200, r.text
        pid = r.json()["id"]

        b = c.get("/api/browse", params={"path": str(lib)}).json()
        assert b["dirs"][0]["name"] == "m"
        assert c.get("/api/browse", params={"path": str(tmp_path)}).status_code == 404

        # Job mit Cron
        r = c.post("/api/jobs", json={"name": "nachts", "profile_id": pid, "paths": [str(lib)], "cron": "0 3 * * *"})
        assert r.status_code == 200, r.text
        job = r.json()
        assert job["next_run"]
        assert c.post("/api/jobs", json={"name": "x", "profile_id": pid, "paths": [str(lib)],
                                         "cron": "kaputt"}).status_code == 400

        prev = poll(c, c.post(f"/api/jobs/{job['id']}/run", params={"dry_run": True}).json()["id"])
        assert prev["queued"] == 1 and prev["items"][0]["action"] == "queue"

        act = poll(c, c.post("/api/enqueue", json={"paths": [str(lib / "m")], "profile_id": pid}).json()["id"])
        assert act["queued"] == 1
        for _ in range(300):
            tasks = c.get("/api/tasks").json()
            if tasks[0]["status"] not in ("queued", "running"):
                break
            time.sleep(0.2)
        assert tasks[0]["status"] == "done", tasks
        assert c.get(f"/api/tasks/{tasks[0]['id']}").json()["log"].startswith("$ ")
        s = c.get("/api/status").json()
        assert s["counts"]["done"] == 1
        assert c.get("/api/capabilities").json()["encoders"]
        assert c.get("/").status_code == 200
