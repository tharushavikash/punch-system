import getpass
from app import init_db,db,password_hash,now

init_db()
code=input('Admin login code: ').strip()
name=input('Admin name: ').strip()
pw=getpass.getpass('Password (12+ characters): ')
if not code or len(code)>40 or not name or len(name)>100 or not 12<=len(pw)<=256:
    raise SystemExit('Invalid details. Use 12-256 characters for the password.')
if pw!=getpass.getpass('Confirm password: '): raise SystemExit('Passwords do not match.')
with db() as c:
    if c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone(): raise SystemExit('An administrator already exists.')
    c.execute("INSERT INTO users(employee_code,name,role,password_hash,created_at) VALUES(?,?,'admin',?,?)",(code,name,password_hash(pw),now()))
print('Administrator created. Run the app and sign in.')
