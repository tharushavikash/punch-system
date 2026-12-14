import os
import re
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
import app

class AttendanceTests(unittest.TestCase):
    def test_workflow(self):
        with tempfile.TemporaryDirectory() as td:
            app.DB=Path(td)/'test.db'; app.init_db()
            with app.db() as c:
                c.execute("INSERT INTO users(employee_code,name,role,password_hash,created_at) VALUES(?,?,'admin',?,?)",('ADMIN','Test Admin',app.password_hash('admin-test-password'),app.now()))
            def login(client,code,password):
                response=client.get('/login'); self.assertEqual(response.status_code,200)
                nonce=client.cookies.get('punch_login')
                return client.post('/login',data={'code':code,'password':password,'nonce':nonce})
            def csrf(response):
                return re.search(r'name="csrf" value="([^"]+)"',response.text).group(1)
            with TestClient(app.app) as admin, TestClient(app.app) as employee, TestClient(app.app) as guest:
                self.assertEqual(guest.get('/admin').status_code,401)
                a=login(admin,'ADMIN','admin-test-password'); self.assertIn('Attendance overview',a.text)
                ac=csrf(a)
                form={'code':'EMP001','name':'Sample Employee','department':'Operations','password':'employee-test-password','csrf':ac}
                self.assertIn('Employee account created',admin.post('/admin/employees',data=form).text)
                self.assertIn('already exists',admin.post('/admin/employees',data=form).text)
                self.assertEqual(admin.post('/admin/employees',data={**form,'csrf':'bad'}).status_code,403)
                e=login(employee,'EMP001','employee-test-password'); self.assertIn('CLOCKED OUT',e.text)
                ec=csrf(e)
                self.assertEqual(employee.get('/admin').status_code,403)
                self.assertEqual(employee.get('/admin/export',params={'start':'2026-01-01','end':'2026-01-01'}).status_code,403)
                self.assertEqual(employee.post('/punch',data={'action':'in','csrf':'bad'}).status_code,403)
                self.assertIn('Office location saved',admin.post('/admin/office-location',data={'lat':'6.927079','lon':'79.861244','radius_m':'200','csrf':ac}).text)
                self.assertIn('Location access is required',employee.post('/punch',data={'action':'in','csrf':ec}).text)
                self.assertIn('Clock-in recorded',employee.post('/punch',data={'action':'in','lat':'6.927100','lon':'79.861250','csrf':ec}).text)
                me_cal=employee.get('/me?tab=time').text
                self.assertIn('Attendance calendar',me_cal)
                self.assertIn('cal-cell present',me_cal)
                self.assertEqual(employee.get('/me?tab=time&month=2025-01').status_code,200)
                self.assertIn('Attendance already updated',employee.post('/punch',data={'action':'in','csrf':ec}).text)
                with app.db() as c:
                    self.assertEqual(c.execute('SELECT count(*) FROM shifts').fetchone()[0],1)
                self.assertIn('Clock-out recorded',employee.post('/punch',data={'action':'out','csrf':ec}).text)
                self.assertIn('Attendance already updated',employee.post('/punch',data={'action':'out','csrf':ec}).text)
                today=app.localdate().isoformat()
                export=admin.get('/admin/export',params={'start':today,'end':today})
                self.assertEqual(export.status_code,200); self.assertIn('EMP001,Sample Employee,Operations',export.text); self.assertIn('Complete',export.text); self.assertIn('6.9271,79.86125',export.text)
                self.assertEqual(employee.get('/admin/export-pdf',params={'start':today,'end':today}).status_code,403)
                pdf_res=admin.get('/admin/export-pdf',params={'start':today,'end':today})
                self.assertEqual(pdf_res.status_code,200); self.assertEqual(pdf_res.headers['content-type'],'application/pdf'); self.assertTrue(pdf_res.content.startswith(b'%PDF'))
                self.assertIn('punch_out',admin.get('/admin/audit').text)
                self.assertIn('On-site',admin.get('/admin').text)
                self.assertIn('Sample Employee',admin.get('/admin').text)
                with app.db() as c:
                    uid=c.execute("SELECT id FROM users WHERE employee_code='EMP001'").fetchone()[0]
                self.assertIn('EMP001',admin.get('/admin',params={'start':today,'end':today,'uid':uid}).text)
                self.assertIn('No records in this date range',admin.get('/admin',params={'start':today,'end':today,'uid':9999}).text)
                self.assertNotIn('EMP001',admin.get('/admin/export',params={'start':today,'end':today,'uid':9999}).text)
                self.assertEqual(employee.post('/admin/daily-shifts',data={'uid':uid,'shift_date':today,'start_time':'09:00','end_time':'18:00','label':'Day','csrf':ec}).status_code,403)
                self.assertIn('Daily shift saved',admin.post('/admin/daily-shifts',data={'uid':uid,'shift_date':today,'start_time':'09:00','end_time':'18:00','label':'Day','csrf':ac}).text)
                self.assertIn('9:00 am',employee.get('/me').text)
                with app.db() as c:
                    sid=c.execute('SELECT id FROM daily_shifts WHERE user_id=? AND shift_date=?',(uid,today)).fetchone()[0]
                self.assertIn('Daily shift removed',admin.post(f'/admin/daily-shifts/{sid}/delete',data={'csrf':ac}).text)
                self.assertEqual(employee.post('/admin/attendance',data={'uid':uid,'clock_in':f'{today}T09:00','clock_out':f'{today}T17:00','csrf':ec}).status_code,403)
                self.assertIn('Attendance record saved',admin.post('/admin/attendance',data={'uid':uid,'clock_in':f'{today}T09:00','clock_out':f'{today}T17:00','csrf':ac}).text)
                self.assertIn('Clock-out must be at or after clock-in',admin.post('/admin/attendance',data={'uid':uid,'clock_in':f'{today}T18:00','clock_out':f'{today}T17:00','csrf':ac}).text)
                self.assertIn('Attendance record saved',admin.post('/admin/attendance',data={'uid':uid,'clock_in':f'{today}T19:00','clock_out':'','csrf':ac}).text)
                self.assertIn('already has an open shift',admin.post('/admin/attendance',data={'uid':uid,'clock_in':f'{today}T20:00','clock_out':'','csrf':ac}).text)
                self.assertIn('attendance_recorded',admin.get('/admin/audit').text)
                # Close the admin-created open shift via employee punch-out so deactivation succeeds
                self.assertIn('Clock-out recorded',employee.post('/punch',data={'action':'out','csrf':ec}).text)
                self.assertIn('Password reset',admin.post(f'/admin/employees/{uid}/reset',data={'password':'new-test-password','csrf':ac}).text)
                self.assertEqual(employee.get('/me').status_code,401)
                self.assertIn('Invalid employee code',login(employee,'EMP001','employee-test-password').text)
                self.assertIn('CLOCKED OUT',login(employee,'EMP001','new-test-password').text)
                self.assertIn('Employee status updated',admin.post(f'/admin/employees/{uid}/toggle',data={'csrf':ac}).text)
                self.assertEqual(employee.get('/me').status_code,401)
                self.assertIn('Invalid employee code',login(employee,'EMP001','new-test-password').text)

    def test_bootstrap_admin(self):
        with tempfile.TemporaryDirectory() as td:
            app.DB=Path(td)/'boot.db'; app.init_db()
            prev={k:os.environ.get(k) for k in ('PUNCH_ADMIN_CODE','PUNCH_ADMIN_PASSWORD','PUNCH_ADMIN_NAME')}
            try:
                os.environ['PUNCH_ADMIN_CODE']='BOOTADMIN'
                os.environ['PUNCH_ADMIN_PASSWORD']='bootstrap-test-pw'
                os.environ['PUNCH_ADMIN_NAME']='Boot Admin'
                app.bootstrap_admin()
                with app.db() as c:
                    row=c.execute("SELECT employee_code,name,role FROM users WHERE role='admin'").fetchone()
                self.assertEqual((row['employee_code'],row['name'],row['role']),('BOOTADMIN','Boot Admin','admin'))
            finally:
                for k,v in prev.items():
                    if v is None: os.environ.pop(k,None)
                    else: os.environ[k]=v

if __name__=='__main__': unittest.main()
