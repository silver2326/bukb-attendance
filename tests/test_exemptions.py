"""Practice-day advance notice: permission, deadline, history and fee waiver."""
import importlib.util
import os
import sys
from datetime import datetime
from fastapi.testclient import TestClient


def test_exemption_deadline_and_fee_waiver(tmp_path, monkeypatch):
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    sys.path.insert(0, root)
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.delenv('REQUIRE_DATABASE_URL', raising=False)
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('ADMIN_USERNAME', 'bostonu_kb')
    monkeypatch.setenv('ADMIN_PASSWORD', 'example-test-admin-password')
    spec = importlib.util.spec_from_file_location('test_exemption_app', os.path.join(root,'app.py'))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    clock = lambda h,m,s=0: setattr(mod, 'now', lambda:datetime(2026,11,4,h,m,s,tzinfo=mod.TZ))
    admin=TestClient(mod.app); student=TestClient(mod.app); other=TestClient(mod.app)
    clock(11,55)
    assert admin.post('/api/login',json={'username':'bostonu_kb','password':'example-test-admin-password'}).status_code==200
    for user in ['minsu','seoyeon']:
        r=admin.post('/api/admin/students',json={'name':user,'username':user,'password':'TestPassword123!'})
        assert r.status_code==200,r.text
    assert student.post('/api/login',json={'username':'minsu','password':'TestPassword123!'}).status_code==200
    assert other.post('/api/login',json={'username':'seoyeon','password':'TestPassword123!'}).status_code==200
    # Only the admin can register practice dates; must be registered first.
    assert student.post('/api/admin/practices',json={'practice_date':'2026-11-04'}).status_code==403
    assert student.post('/api/student/exemptions',json={'practice_date':'2026-11-04','kind':'late'}).status_code==404
    assert admin.post('/api/admin/practices',json={'practice_date':'2026-11-04','location':'FitRec Court 2'}).status_code==200
    assert len(student.get('/api/student/practices').json())==1
    # 11:59 deadline succeeds; same student can edit or cancel before noon.
    clock(11,59,59)
    result=student.post('/api/student/exemptions',json={'practice_date':'2026-11-04','kind':'late','reason':'Class overlaps'})
    assert result.status_code==200,result.text
    assert result.json()['auto_approved']
    assert student.get('/api/student/exemptions').json()[0]['kind']=='late'
    assert admin.get('/api/admin/exemptions').json()[0]['reason']=='Class overlaps'
    assert student.post('/api/student/exemptions',json={'practice_date':'2026-11-04','kind':'absence'}).status_code==200
    assert student.delete('/api/student/exemptions/2026-11-04').status_code==200
    clock(12,0,0)
    assert student.post('/api/student/exemptions',json={'practice_date':'2026-11-04','kind':'late'}).status_code==200
    # Late notice waives late fee, but if never checks in the student still counts as absent.
    overview=admin.get('/api/admin/overview?date=2026-11-04').json()
    assert overview['unexcused_absent']==2
    assert 'Absent (late fee waived' in admin.get('/api/admin/export.csv?date=2026-11-04').text
    clock(12,0,1)
    assert other.post('/api/student/exemptions',json={'practice_date':'2026-11-04','kind':'absence'}).status_code==403
    assert student.post('/api/student/exemptions',json={'practice_date':'2026-11-04','kind':'absence'}).status_code==403
    assert student.delete('/api/student/exemptions/2026-11-04').status_code==403
    # On the same day at 6:15 PM, this person's normal $40 fee becomes $0.
    clock(18,15)
    geo={'lat':42.35,'lon':-71.11,'accuracy':5}
    assert admin.post('/api/admin/start',json=geo).status_code==200
    with mod.db() as con:
        station=mod.station_for_today(con)
    token=mod.sign_qr('2026-11-04',station['qr_token_id'])
    checked=student.post('/api/checkin',json={'token':token,**geo})
    assert checked.status_code==200,checked.text
    assert checked.json()['fee_dollars']==0
    assert student.get('/api/student/status').json()['exemption']['kind']=='late'
    assert admin.get('/api/admin/overview?date=2026-11-04').json()['total_fees']==0


def test_exemption_date_windows(tmp_path, monkeypatch):
    root=os.path.abspath(os.path.join(os.path.dirname(__file__),'..'))
    sys.path.insert(0,root)
    monkeypatch.delenv('DATABASE_URL',raising=False)
    monkeypatch.delenv('REQUIRE_DATABASE_URL',raising=False)
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    modname='test_exemption_times'
    spec=importlib.util.spec_from_file_location(modname,os.path.join(root,'app.py'))
    mod=importlib.util.module_from_spec(spec);sys.modules[spec.name]=mod;spec.loader.exec_module(mod)
    at=lambda h,m,s=0:datetime(2026,11,4,h,m,s,tzinfo=mod.TZ)
    assert mod.exemption_open('2026-11-04',at(11,59,59))
    assert mod.exemption_open('2026-11-04',at(12,0,0))
    assert not mod.exemption_open('2026-11-04',at(12,0,1))
    assert mod.exemption_open('2026-11-05',at(22,30))
    assert not mod.exemption_open('2026-11-03',at(9,0))


def test_two_week_notice_window(tmp_path, monkeypatch):
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.delenv('REQUIRE_DATABASE_URL', raising=False)
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    spec = importlib.util.spec_from_file_location('bukb_two_weeks', os.path.join(root, 'app.py'))
    mod = importlib.util.module_from_spec(spec); sys.modules[spec.name]=mod; spec.loader.exec_module(mod)
    at = datetime(2026, 11, 4, 22, 30, tzinfo=mod.TZ)
    assert mod.exemption_open('2026-11-18', at)  # Exactly two weeks out
    assert not mod.exemption_open('2026-11-19', at)  # Beyond two weeks
    assert not mod.exemption_open('2026-11-03', at)


def test_off_day_fee_stays_zero(tmp_path, monkeypatch):
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    sys.path.insert(0, root)
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.delenv('REQUIRE_DATABASE_URL', raising=False)
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('ADMIN_USERNAME', 'testcoach')
    monkeypatch.setenv('ADMIN_PASSWORD', 'TestPasswordStrong!')
    spec=importlib.util.spec_from_file_location('bukb_offday', os.path.join(root, 'app.py'))
    mod=importlib.util.module_from_spec(spec);sys.modules[spec.name]=mod;spec.loader.exec_module(mod)
    mod.now=lambda: datetime(2026,11,4,22,30,tzinfo=mod.TZ)
    admin=TestClient(mod.app)
    assert admin.post('/api/login',json={'username':'testcoach','password':'TestPasswordStrong!'}).status_code==200
    student=admin.post('/api/admin/students',json={'username':'tester','name':'Tester','password':'StrongPass1234!'}); assert student.status_code==200
    pupil=TestClient(mod.app)
    assert pupil.post('/api/login',json={'username':'tester','password':'StrongPass1234!'}).status_code==200
    config=pupil.get('/api/public/config').json()
    assert config['practice_today'] is False and config['current_fee']==0 and config['open'] is False
    status=pupil.get('/api/student/status').json()
    assert status['practice_today'] is False and status['current_fee']==0
    overview=admin.get('/api/admin/overview?date=2026-11-04').json()
    assert overview['unexcused_absent']==0
    assert admin.post('/api/admin/start',json={'lat':42.35,'lon':-71.11,'accuracy':5}).status_code==403
    assert pupil.post('/api/checkin',json={'lat':42.35,'lon':-71.11,'accuracy':5,'token':'invalid'}).status_code==403
    assert admin.post('/api/admin/practices',json={'practice_date':'2026-11-04'}).status_code==200
    config=pupil.get('/api/public/config').json()
    assert config['practice_today'] is True and config['current_fee']==0 and config['open'] is True  # No QR yet, no fee
