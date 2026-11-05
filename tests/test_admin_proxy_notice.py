"""Admins can register messaging notices without a manually entered time."""
import importlib.util
import sys
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient


def test_admin_proxy_waived_or_late(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.delenv('REQUIRE_DATABASE_URL', raising=False)
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('ADMIN_USERNAME', 'coach')
    monkeypatch.setenv('ADMIN_PASSWORD', 'StrongPasswordForTest!')
    sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location('bukb_proxy_notice_test', str(root/'app.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.now = lambda: datetime(2026, 11, 4, 19, 15, tzinfo=module.TZ)
    admin = TestClient(module.app)
    student = TestClient(module.app)
    assert admin.post('/api/login', json={'username': 'coach', 'password': 'StrongPasswordForTest!'}).status_code == 200
    assert admin.post('/api/admin/students',json={'name':'Soeun','username':'silver','password':'LongPass12345!'}).status_code==200
    uid = admin.get('/api/admin/overview?date=2026-11-04').json()['students'][0]['id']
    assert student.post('/api/login',json={'username':'silver','password':'LongPass12345!'}).status_code==200
    day = '2026-11-07'
    payload={'student_id':uid,'practice_date':day,'kind':'absence','waived':False,'reason':'카톡으로 늦게 연락'}
    assert admin.post('/api/admin/practices',json={'practice_date':day}).status_code==200
    assert student.post('/api/admin/exemptions/manual',json=payload).status_code==403
    late = admin.post('/api/admin/exemptions/manual',json=payload)
    assert late.status_code==200,late.text
    assert late.json()['waived'] is False
    overview=admin.get('/api/admin/overview?date='+day).json()
    assert overview['students'][0]['exemption_waived']==0
    assert overview['unexcused_absent']==1
    student_practices=student.get('/api/student/practices').json()
    assert student_practices[0]['exemption_source']=='admin'
    assert student_practices[0]['exemption_waived']==0
    assert student.get('/api/student/exemptions').json()[0]['waived']==0
    assert 'late notice, not excused' in admin.get('/api/admin/export.csv?date='+day).text
    # Manager can later change choice without entering any timestamp.
    payload.update({'waived':True,'kind':'late'})
    result=admin.post('/api/admin/exemptions/manual',json=payload)
    assert result.status_code==200,result.text
    assert result.json()['waived'] is True
    assert admin.get('/api/admin/overview?date='+day).json()['students'][0]['exemption_waived']==1
    assert student.get('/api/student/practices').json()[0]['exemption_source']=='admin'
    assert admin.get('/api/admin/exemptions').json()[0]['source']=='admin'
    assert admin.get('/api/admin/exemptions').json()[0]['waived']==1
    # Only administrators may modify administrator-entered notices.
    assert student.delete('/api/student/exemptions/'+day).status_code==404
    assert student.post('/api/student/exemptions',json={'practice_date':day,'kind':'absence'}).status_code==409


def test_existing_student_notice_not_overridden_as_late(tmp_path, monkeypatch):
    root=Path(__file__).resolve().parents[1]
    monkeypatch.delenv('DATABASE_URL',raising=False)
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    monkeypatch.setenv('ADMIN_USERNAME','coach')
    monkeypatch.setenv('ADMIN_PASSWORD','StrongPasswordForTest!')
    sys.path.insert(0,str(root))
    spec=importlib.util.spec_from_file_location('bukb_proxy_override_test',str(root/'app.py'))
    module=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=module
    spec.loader.exec_module(module)
    module.now=lambda:datetime(2026,11,4,11,0,tzinfo=module.TZ)
    admin=TestClient(module.app); student=TestClient(module.app)
    admin.post('/api/login',json={'username':'coach','password':'StrongPasswordForTest!'})
    admin.post('/api/admin/students',json={'name':'Alice','username':'alice','password':'LongPass12345!'})
    uid=admin.get('/api/admin/overview?date=2026-11-04').json()['students'][0]['id']
    student.post('/api/login',json={'username':'alice','password':'LongPass12345!'})
    admin.post('/api/admin/practices',json={'practice_date':'2026-11-04'})
    assert student.post('/api/student/exemptions',json={'practice_date':'2026-11-04','kind':'absence'}).status_code==200
    module.now=lambda:datetime(2026,11,4,14,0,tzinfo=module.TZ)
    resp=admin.post('/api/admin/exemptions/manual',json={'student_id':uid,'practice_date':'2026-11-04','kind':'late','waived':False})
    assert resp.status_code==409
    assert admin.get('/api/admin/exemptions').json()[0]['source']=='student'
