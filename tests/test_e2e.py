"""E2E API tests: use an isolated DB, no GPS/browser permissions necessary."""
import importlib.util
import json
import os
import sys
from datetime import datetime

from fastapi.testclient import TestClient


def test_attendance_fees_and_daily_browser_limit(tmp_path):
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
    os.environ.pop('DATABASE_URL', None)
    os.environ.pop('REQUIRE_DATABASE_URL', None)
    os.environ['DATA_DIR'] = str(tmp_path)
    os.environ['ADMIN_USERNAME'] = 'coach'
    os.environ['ADMIN_PASSWORD'] = 'StrongCoachTestPassword!'
    os.environ['LATE_FEE_INTERVAL_MINUTES'] = '10'
    os.environ['LATE_FEE_DOLLARS'] = '3'
    spec = importlib.util.spec_from_file_location('courtcheck_under_test', os.path.join(os.path.dirname(__file__), '..', 'app.py'))
    app_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app_mod)

    def clock(h, m, sec=0):
        app_mod.now = lambda: datetime(2026, 11, 4, h, m, sec, tzinfo=app_mod.TZ)

    admin = TestClient(app_mod.app)
    a = TestClient(app_mod.app)
    b = TestClient(app_mod.app)
    other_browser = TestClient(app_mod.app)

    def post(client, endpoint, data):
        return client.post(endpoint, json=data)

    clock(18, 0)
    assert post(admin, '/api/login', {'username':'coach','password':'StrongCoachTestPassword!'}).status_code == 200
    for name,user in [('김민수','minsu'),('이서연','seoyeon')]:
        r=post(admin,'/api/admin/students',{'name':name,'username':user,'password':'1234abcd!'})
        assert r.status_code == 200, r.text
    assert post(a, '/api/login', {'username':'minsu','password':'1234abcd!'}).status_code == 200
    assert post(b, '/api/login', {'username':'seoyeon','password':'1234abcd!'}).status_code == 200
    assert post(other_browser, '/api/login', {'username':'minsu','password':'1234abcd!'}).status_code == 200

    # QR attendance is only available on an explicitly scheduled practice day.
    assert post(admin, '/api/admin/practices', {'practice_date':'2026-11-04','location':'Court 2'}).status_code == 200
    geo={'lat':42.35, 'lon':-71.11, 'accuracy':5}
    assert post(admin,'/api/admin/start',geo).status_code == 200
    with app_mod.db() as con:
        station=app_mod.station_for_today(con)
    token=app_mod.sign_qr('2026-11-04',station['qr_token_id'])
    assert admin.get('/api/admin/qr.png').status_code == 200
    initial_qr=admin.get('/api/admin/qr.png').content
    assert initial_qr == admin.get('/api/admin/qr.png').content
    # Two separate admin logins display exactly the same QR.
    display=TestClient(app_mod.app)
    assert post(display,'/api/login',{'username':'coach','password':'StrongCoachTestPassword!'}).status_code == 200
    display_overview=display.get('/api/admin/overview').json()
    assert display_overview['station_owner'] is False
    assert display_overview['qr_available'] is True
    assert display.get('/api/admin/qr.png').content == initial_qr
    # The newest QR-start device takes over GPS without changing the QR token.
    second_geo=dict(geo,lat=42.355)
    joined=post(display,'/api/admin/start',second_geo)
    assert joined.status_code == 200 and joined.json()['mode']=='owner'
    with app_mod.db() as con:
        new_primary=app_mod.station_for_today(con)
    assert new_primary['session_id'] != station['session_id']
    assert new_primary['qr_token_id'] == station['qr_token_id']
    assert new_primary['started_at'] == station['started_at']
    assert new_primary['lat'] == second_geo['lat']
    assert display.get('/api/admin/qr.png').content == initial_qr
    assert admin.get('/api/admin/qr.png').content == initial_qr
    assert admin.get('/api/admin/overview').json()['station_owner'] is False
    assert display.get('/api/admin/overview').json()['station_owner'] is True
    assert post(admin,'/api/admin/location',geo).status_code == 409
    assert post(display,'/api/admin/location',second_geo).status_code == 200
    assert post(a,'/api/checkin',{'token':token,**geo}).json()['fee_dollars'] == 0
    duplicate=post(a,'/api/checkin',{'token':token,**geo})
    assert duplicate.status_code == 200 and duplicate.json()['duplicate'] is True
    assert duplicate.json()['fee_dollars'] == 0

    clock(18,4)
    assert app_mod.late_fee(app_mod.now()) == 3
    assert post(display,'/api/admin/location',second_geo).status_code == 200
    assert post(b,'/api/checkin',{'token':token,**geo}).json()['fee_dollars'] == 3
    overview=admin.get('/api/admin/overview').json()
    assert overview['present'] == 2 and overview['total_fees']==3
    assert admin.get('/api/admin/export.csv').status_code == 200
    assert 'Late Fee' in admin.get('/api/admin/export.csv').text
    assert app_mod.late_fee(datetime(2026,11,4,18,13,1,tzinfo=app_mod.TZ)) == 6

    # Account switching is allowed at LOGIN, but one browser cannot check
    # in a second student on the same date.
    assert post(admin,'/api/admin/students',{'name':'박유진','username':'yujin','password':'1234abcd!'}).status_code == 200
    assert post(a,'/api/login',{'username':'yujin','password':'1234abcd!'}).status_code == 200
    assert post(a,'/api/checkin',{'token':token,**geo}).status_code == 409
    assert other_browser.get('/student').status_code == 200
    assert admin.get('/admin').status_code == 200
    assert a.get('/scan?code='+token).status_code == 200
    # Yujin can use another browser without any admin reset.
    c=TestClient(app_mod.app)
    assert post(c,'/api/login',{'username':'yujin','password':'1234abcd!'}).status_code == 200
    clock(18,14)
    assert post(display,'/api/admin/location',second_geo).status_code == 200
    assert post(c,'/api/checkin',{'token':token,**dict(geo,lat=43)}).status_code == 403
    assert post(c,'/api/checkin',{'token':token,**geo}).json()['fee_dollars'] == 6

    # Yesterday's fixed QR cannot be reused on the next calendar day.
    from fastapi import HTTPException
    import pytest
    with pytest.raises(HTTPException) as exc:
        app_mod.verify_qr(token,datetime(2026,11,5,18,0,tzinfo=app_mod.TZ),station['qr_token_id'])
    assert exc.value.status_code == 400
    with open(os.path.join(os.path.dirname(__file__), '..', 'static', 'index.html'),encoding='utf8') as f:
        assert '로그인' in f.read()
