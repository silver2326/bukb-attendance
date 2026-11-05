"""Admin edits, fine receipt checkbox accounting, and static branding."""
import importlib.util
import os
import sys
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient


def test_admin_payment_budget_and_edit(tmp_path, monkeypatch):
    root=Path(__file__).resolve().parents[1]
    monkeypatch.delenv('DATABASE_URL',raising=False)
    monkeypatch.delenv('REQUIRE_DATABASE_URL',raising=False)
    monkeypatch.setenv('DATA_DIR',str(tmp_path))
    monkeypatch.setenv('ADMIN_USERNAME','coach')
    monkeypatch.setenv('ADMIN_PASSWORD','StrongPasswordForTest!')
    sys.path.insert(0,str(root))
    spec=importlib.util.spec_from_file_location('bukb_finance_test',str(root/'app.py'))
    mod=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=mod
    spec.loader.exec_module(mod)
    mod.now=lambda: datetime(2026,11,4,19,0,tzinfo=mod.TZ)
    c=TestClient(mod.app)
    assert c.post('/api/login',json={'username':'coach','password':'StrongPasswordForTest!'}).status_code==200
    student=c.post('/api/admin/students',json={'name':'Tester','username':'tester','password':'LongPass1234!'}).json()
    uid=c.get('/api/admin/overview?date=2026-11-04').json()['students'][0]['id']
    assert c.get('/static/bukb-logo.svg').status_code==200
    day='2026-11-04'
    assert c.post('/api/admin/attendance/manual',json={'student_id':uid,'attendance_date':day,'note':'QR 위치 오류'}).status_code==200
    edit=c.patch(f'/api/admin/attendance/{uid}',json={'attendance_date':day,'status':'late','fee_dollars':20,'reason':'관리자 지각 정정'})
    assert edit.status_code==200,edit.text
    overview=c.get('/api/admin/overview?date='+day).json()
    assert overview['students'][0]['fee_dollars']==20
    init=c.get('/api/admin/budget').json()['summary']
    assert init['income_cents']==0 and init['fine_unpaid_cents']==2000
    paid=c.post('/api/admin/attendance/payment',json={'attendance_date':day,'student_id':uid,'paid':True})
    assert paid.status_code==200,paid.text
    after=c.get('/api/admin/budget').json()['summary']
    assert after['income_cents']==2000 and after['fine_received_cents']==2000 and after['fine_unpaid_cents']==0
    must_uncheck=c.patch(f'/api/admin/attendance/{uid}',json={'attendance_date':day,'status':'on_time','fee_dollars':0,'reason':'비용 정정'})
    assert must_uncheck.status_code==409
    transaction=c.post('/api/admin/budget/entries',json={'entry_date':day,'kind':'income','category':'회비','amount_cents':5000,'note':'입금'})
    assert transaction.status_code==200,transaction.text
    assert c.post('/api/admin/budget/entries',json={'entry_date':day,'kind':'expense','category':'대관비','amount_cents':1500,'note':'코트'}).status_code==200
    summary=c.get('/api/admin/budget').json()['summary']
    assert summary['income_cents']==7000 and summary['expense_cents']==1500 and summary['balance_cents']==5500
    assert c.post('/api/admin/attendance/payment',json={'attendance_date':day,'student_id':uid,'paid':False}).status_code==200
    after_uncheck=c.get('/api/admin/budget').json()['summary']
    assert after_uncheck['income_cents']==5000 and after_uncheck['fine_unpaid_cents']==2000
    assert c.patch(f'/api/admin/attendance/{uid}',json={'attendance_date':day,'status':'on_time','fee_dollars':0,'reason':'사실관계 확인'}).status_code==200
    after_edit=c.get('/api/admin/budget').json()['summary']
    assert after_edit['fine_unpaid_cents']==0 and after_edit['balance_cents']==3500
    assert len(c.get('/api/admin/attendance/edits').json())>=3
    assert '지각비' in c.get('/api/admin/budget/export.csv').text or c.get('/api/admin/budget/export.csv').status_code==200
