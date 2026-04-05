import os, time, datetime, hashlib, hmac, base64, logging
import jwt, mysql.connector
from mysql.connector import pooling
from flask import Flask, jsonify, request
from flask_cors import CORS
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST

app = Flask(__name__)
CORS(app)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

AUTH_REQUESTS = Counter("auth_request_total",   "Total auth requests", ["endpoint","status"])
AUTH_LATENCY  = Histogram("auth_latency_seconds","Auth latency",        ["endpoint"])

DB_CONFIG = {
    "host":     os.environ.get("DB_HOST",     "mysql-service"),
    "port":     int(os.environ.get("DB_PORT","3306")),
    "database": os.environ.get("DB_NAME",     "authdb"),
    "user":     os.environ.get("DB_USER",     "authuser"),
    "password": os.environ.get("DB_PASSWORD", ""),
}
JWT_SECRET    = os.environ.get("JWT_SECRET","changeme")
JWT_EXP_HOURS = int(os.environ.get("JWT_EXP_HOURS","24"))

pool = None

def init_db_pool(retries=10, delay=5):
    global pool
    for i in range(1, retries+1):
        try:
            pool = pooling.MySQLConnectionPool(pool_name="auth", pool_size=5, **DB_CONFIG)
            logger.info("DB pool ready")
            return
        except Exception as e:
            logger.warning(f"DB attempt {i}/{retries}: {e}")
            time.sleep(delay)
    raise RuntimeError("Cannot connect to MySQL")

def get_conn(): return pool.get_connection()

def create_tables():
    conn = get_conn(); cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS users (
        id INT AUTO_INCREMENT PRIMARY KEY,
        username VARCHAR(80) NOT NULL UNIQUE,
        email VARCHAR(120) NOT NULL UNIQUE,
        password VARCHAR(256) NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
    conn.commit(); cur.close(); conn.close()
    logger.info("Schema ready")

def hash_password(pwd):
    salt = os.urandom(16)
    dk   = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt, 260000)
    return base64.b64encode(salt+dk).decode()

def verify_password(pwd, stored):
    raw  = base64.b64decode(stored.encode())
    salt = raw[:16]; dk = raw[16:]
    dk2  = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt, 260000)
    return hmac.compare_digest(dk, dk2)

def generate_token(uid, uname):
    payload = {"sub": uid, "username": uname,
                "iat": datetime.datetime.utcnow(),
                "exp": datetime.datetime.utcnow()+datetime.timedelta(hours=JWT_EXP_HOURS)}
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")

@app.route("/health/live")
def liveness(): return jsonify({"status":"alive"}), 200

@app.route("/health/ready")
def readiness():
    try:
        c = get_conn(); c.close()
        return jsonify({"status":"ready"}), 200
    except Exception as e:
        return jsonify({"status":"not ready","reason":str(e)}), 503

@app.route("/metrics")
def metrics(): return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}

@app.route("/auth/register", methods=["POST"])
def register():
    t0   = time.time()
    data = request.get_json(silent=True) or {}
    for f in ["username","email","password"]:
        if not data.get(f): return jsonify({"error":f"'{f}' required"}), 400
    if len(data["password"]) < 8:
        return jsonify({"error":"Password >= 8 chars"}), 400
    try:
        conn = get_conn(); cur = conn.cursor()
        cur.execute("INSERT INTO users (username,email,password) VALUES (%s,%s,%s)",
                    (data["username"].strip(), data["email"].strip().lower(),
                     hash_password(data["password"])))
        conn.commit(); uid = cur.lastrowid; cur.close(); conn.close()
        AUTH_REQUESTS.labels("/auth/register","201").inc()
        AUTH_LATENCY.labels("/auth/register").observe(time.time()-t0)
        return jsonify({"message":"User created","token":generate_token(uid,data["username"])}), 201
    except mysql.connector.IntegrityError:
        AUTH_REQUESTS.labels("/auth/register","409").inc()
        return jsonify({"error":"Username or email already exists"}), 409
    except Exception:
        logger.exception("Register error")
        return jsonify({"error":"Internal server error"}), 500

@app.route("/auth/login", methods=["POST"])
def login():
    t0   = time.time()
    data = request.get_json(silent=True) or {}
    for f in ["username","password"]:
        if not data.get(f): return jsonify({"error":f"'{f}' required"}), 400
    try:
        conn = get_conn(); cur = conn.cursor(dictionary=True)
        cur.execute("SELECT id,password FROM users WHERE username=%s",(data["username"].strip(),))
        user = cur.fetchone(); cur.close(); conn.close()
        if not user or not verify_password(data["password"], user["password"]):
            AUTH_REQUESTS.labels("/auth/login","401").inc()
            return jsonify({"error":"Invalid credentials"}), 401
        AUTH_REQUESTS.labels("/auth/login","200").inc()
        AUTH_LATENCY.labels("/auth/login").observe(time.time()-t0)
        return jsonify({"message":"Login successful",
                        "token":generate_token(user["id"],data["username"])}), 200
    except Exception:
        logger.exception("Login error")
        return jsonify({"error":"Internal server error"}), 500

@app.route("/auth/verify", methods=["POST"])
def verify():
    token = request.headers.get("Authorization","").replace("Bearer ","")
    if not token: return jsonify({"error":"No token"}), 401
    try:
        p = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        return jsonify({"valid":True,"user_id":p["sub"],"username":p["username"]}), 200
    except jwt.ExpiredSignatureError:
        return jsonify({"valid":False,"error":"Token expired"}), 401
    except jwt.InvalidTokenError:
        return jsonify({"valid":False,"error":"Invalid token"}), 401

if __name__ == "__main__":
    init_db_pool(); create_tables()
    app.run(host="0.0.0.0", port=5001)
else:
    init_db_pool(); create_tables()
