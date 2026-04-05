import os, requests, time, logging
from flask import Flask, jsonify, request
from flask_cors import CORS
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST

app = Flask(__name__)
CORS(app)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

REQUEST_COUNT   = Counter("weather_request_total", "Total requests", ["method","endpoint","status"])
REQUEST_LATENCY = Histogram("weather_request_latency_seconds", "Latency", ["endpoint"])

RAPIDAPI_KEY  = os.environ.get("RAPIDAPI_KEY", "")
RAPIDAPI_HOST = os.environ.get("RAPIDAPI_HOST", "weatherapi-com.p.rapidapi.com")

@app.route("/health/live")
def liveness():
    return jsonify({"status": "alive"}), 200

@app.route("/health/ready")
def readiness():
    if not RAPIDAPI_KEY:
        return jsonify({"status": "not ready", "reason": "missing RAPIDAPI_KEY"}), 503
    return jsonify({"status": "ready"}), 200

@app.route("/metrics")
def metrics():
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}

@app.route("/")
def get_weather():
    city  = request.args.get("city", "London")
    start = time.time()
    try:
        headers = {"X-RapidAPI-Key": RAPIDAPI_KEY, "X-RapidAPI-Host": RAPIDAPI_HOST}
        resp    = requests.get(f"https://{RAPIDAPI_HOST}/current.json",
                               headers=headers, params={"q": city}, timeout=5)
        resp.raise_for_status()
        d = resp.json()
        result = {
            "city": d["location"]["name"], "country": d["location"]["country"],
            "temperature": d["current"]["temp_c"], "feels_like": d["current"]["feelslike_c"],
            "humidity": d["current"]["humidity"], "wind_kph": d["current"]["wind_kph"],
            "condition": d["current"]["condition"]["text"],
            "icon": d["current"]["condition"]["icon"],
            "uv": d["current"]["uv"], "last_updated": d["current"]["last_updated"],
        }
        REQUEST_COUNT.labels("GET", "/", "200").inc()
        REQUEST_LATENCY.labels("/").observe(time.time() - start)
        return jsonify(result), 200
    except requests.exceptions.Timeout:
        REQUEST_COUNT.labels("GET", "/", "504").inc()
        return jsonify({"error": "upstream timeout"}), 504
    except Exception as e:
        REQUEST_COUNT.labels("GET", "/", "500").inc()
        logger.exception(f"Error for city={city}")
        return jsonify({"error": "internal server error"}), 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
