"""Sets a new password for the app's database user and saves it in .env.

Run from the project folder:  python -m scripts.set_db_password
"""

import getpass
import re
import secrets
from pathlib import Path

import pymysql
from dotenv import dotenv_values

env_path = Path(".env")
env = dotenv_values(env_path)
host = env["DB_HOST"]
port = int(env.get("DB_PORT") or 3306)
app_user = env.get("DB_USER") or "card_checker_app"
db_name = env.get("DB_NAME") or "card_content_checker"

# 1. Log in to RDS as the admin (the same login you use in DBeaver)
admin_user = input("RDS admin username [admin]: ").strip() or "admin"
admin_pw = getpass.getpass("RDS admin password (typing is hidden): ")

# 2. Make a new random password and set it in MySQL
new_pw = secrets.token_hex(16)
conn = pymysql.connect(host=host, port=port, user=admin_user, password=admin_pw, connect_timeout=10)
with conn.cursor() as cur:
    cur.execute("ALTER USER %s@'%%' IDENTIFIED BY %s", (app_user, new_pw))
conn.close()
print(f"New password set in MySQL for {app_user}.")

# 3. Save the same password in .env (replaces the old DB_PASSWORD line)
text = env_path.read_text()
line = f"DB_PASSWORD={new_pw}"
if re.search(r"^DB_PASSWORD=.*$", text, flags=re.M):
    text = re.sub(r"^DB_PASSWORD=.*$", line, text, flags=re.M)
else:
    text = text.rstrip("\n") + "\n" + line + "\n"
env_path.write_text(text)
print("Saved in .env.")

# 4. Test: log in as the app user with the new password
conn = pymysql.connect(host=host, port=port, user=app_user, password=new_pw, database=db_name, connect_timeout=10)
with conn.cursor() as cur:
    cur.execute("SELECT DATABASE()")
    print("Connected to", cur.fetchone()[0])
conn.close()