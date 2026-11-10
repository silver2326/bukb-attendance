"""Event-specific schedule, three-minute grace, any-time QR, late QR extension."""
import importlib.util
import os
import sys
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient


def test_custom_game_time_and_full_day_qr(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REQUIRE_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADMIN_USERNAME", "coach")
    monkeypatch.setenv("ADMIN_PASSWORD", "StrongPasswordForTest!")
    monkeypatch.setenv("LATE_FEE_INTERVAL_MINUTES", "10")
    monkeypatch.setenv("LATE_FEE_DOLLARS", "3")
    sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location("bukb_dynamic_times", str(root / "app.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    clock = lambda hh, mm, ss=0: setattr(mod, "now", lambda: datetime(2026, 11, 4, hh, mm, ss, tzinfo=mod.TZ))
    clock(8, 0)
    admin, student = TestClient(mod.app), TestClient(mod.app)
    assert admin.post("/api/login", json={"username":"coach","password":"StrongPasswordForTest!"}).status_code == 200
    assert admin.post("/api/admin/students", json={"username":"player","name":"Player","password":"StrongStudentPass!"}).status_code == 200
    assert student.post("/api/login", json={"username":"player","password":"StrongStudentPass!"}).status_code == 200
    # Event can be on ANY day; date, start time and type are configurable.
    day = "2026-11-04"
    game = {"practice_date":day,"start_time":"19:00","event_kind":"game","location":"FitRec"}
    assert admin.post("/api/admin/practices", json=game).status_code == 200
    assert admin.post("/api/admin/practices", json=dict(game,start_time="24:00")).status_code == 422
    assert admin.get("/api/admin/practices").json()[0]["start_time"] == "19:00"
    assert student.get("/api/student/practices").json()[0]["event_kind"] == "game"
    config = student.get("/api/public/config").json()
    assert config["open"] is True and config["practice_today"] is True
    assert config["start"] == "19:00" and config["grace_end"] == "19:03"
    geo = {"lat":42.35,"lon":-71.11,"accuracy":5}
    # QR can be opened at 8 AM even though the game starts at 7 PM.
    assert admin.post("/api/admin/start", json=geo).status_code == 200
    assert admin.get("/api/admin/qr.png").status_code == 200
    with mod.db() as con:
        station = mod.station_for_today(con)
    token = mod.sign_qr(day, station["qr_token_id"])
    clock(8, 5)
    assert student.post("/api/checkin", json={"token":token,**geo}).json()["fee_dollars"] == 0
    at = lambda h,m,s=0: datetime(2026,11,4,h,m,s,tzinfo=mod.TZ)
    assert mod.late_fee(at(18,59), station["started_at"],"19:00") == 0
    assert mod.late_fee(at(19,3), station["started_at"],"19:00") == 0
    assert mod.late_fee(at(19,4), station["started_at"],"19:00") == 3
    assert mod.late_fee(at(19,11), station["started_at"],"19:00") == 6
    # Existing schedules without an explicit start continue at 6 PM.
    assert admin.post("/api/admin/practices",json={"practice_date":"2026-11-06"}).status_code == 200
    assert next(p for p in admin.get("/api/admin/practices").json() if p["practice_date"]=="2026-11-06")["start_time"]=="18:00"


def test_late_qr_opener_has_five_minute_fee_grace(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REQUIRE_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADMIN_USERNAME", "coach")
    monkeypatch.setenv("ADMIN_PASSWORD", "StrongPasswordForTest!")
    sys.path.insert(0,str(root))
    spec = importlib.util.spec_from_file_location("bukb_late_open_time",str(root/"app.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    at = lambda h,m,s=0: datetime(2026,11,4,h,m,s,tzinfo=mod.TZ)
    assert mod.late_fee(at(18,0),None,"18:00") == 0
    assert mod.late_fee(at(18,3),None,"18:00") == 0
    assert mod.late_fee(at(18,4),None,"18:00") == 3
    late_open = at(19,10).isoformat()
    assert mod.late_fee(at(19,15),late_open,"19:00") == 0
    assert mod.late_fee(at(19,15,1),late_open,"19:00") == 6
    assert mod.late_fee(at(19,22),late_open,"19:00") == 9
