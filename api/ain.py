"""
FireGuard ML service
MQTT <BASE>/sensor  ->  model klasifikasi (0 aman, 1 gas, 2 api)  ->  MQTT <BASE>/alarm
Juga menyediakan HTTP: GET /health, POST /predict (untuk uji di Swagger /docs).

Letakkan file model di folder yang sama:
  model.pkl   (hasil joblib.dump(model, "model.pkl"); boleh sklearn Pipeline)
  scaler.pkl  (opsional, hanya jika scaler dipisah dari model)
"""
import json
import logging
import os
import random
import threading
import time
from contextlib import asynccontextmanager
from typing import Optional

import joblib
import numpy as np
import paho.mqtt.client as mqtt
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("fireguard-ml")

# ================== KONFIGURASI ==================
BASE_TOPIC = os.getenv("BASE_TOPIC", "fireguard-felix-kristanto")  # harus sama dengan ESP32 & dashboard
MQTT_HOST = os.getenv("MQTT_HOST", "broker.hivemq.com")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MODEL_PATH = os.getenv("MODEL_PATH", "model.pkl")
SCALER_PATH = os.getenv("SCALER_PATH", "scaler.pkl")
 
# PENTING: urutan dan nama fitur HARUS sama dengan saat model dilatih.
# Pilihan yang tersedia dari ESP32: temp, hum, ppm, raw
FEATURES = os.getenv("FEATURES", "temp,hum,ppm").split(",")

LABELS = {0: "aman", 1: "gas", 2: "api"}
T_SENSOR = f"{BASE_TOPIC}/sensor"
T_ALARM = f"{BASE_TOPIC}/alarm"

# ================== MODEL ==================
model = joblib.load(MODEL_PATH)
scaler = joblib.load(SCALER_PATH) if os.path.exists(SCALER_PATH) else None
log.info("Model dimuat: %s | fitur: %s | scaler: %s", type(model).__name__, FEATURES, bool(scaler))


def predict(data: dict) -> dict:
    """data: dict berisi temp, hum, ppm, raw -> {level, prob, probs, label}"""
    x = np.array([[float(data[f]) for f in FEATURES]], dtype=float)
    if scaler is not None:
        x = scaler.transform(x)

    if hasattr(model, "predict_proba"):
        raw_probs = model.predict_proba(x)[0]
        classes = getattr(model, "classes_", range(len(raw_probs)))
        probs = [0.0, 0.0, 0.0]
        for c, p in zip(classes, raw_probs):
            probs[int(c)] = float(p)
        level = int(np.argmax(probs))
        prob = probs[level]
    else:
        level = int(model.predict(x)[0])
        probs = [0.0, 0.0, 0.0]
        probs[level] = 1.0
        prob = 1.0

    return {"level": level, "label": LABELS.get(level, str(level)),
            "prob": round(prob, 4), "probs": [round(p, 4) for p in probs]}


def normalize(d: dict) -> dict:
    """Lengkapi ppm/raw bila salah satunya tidak ada (rumus sama dengan ESP32)."""
    if d.get("ppm") is None and d.get("raw") is not None:
        d["ppm"] = float(d["raw"]) * (10000.0 / 4095.0)
    if d.get("raw") is None and d.get("ppm") is not None:
        d["raw"] = float(d["ppm"]) * (4095.0 / 10000.0)
    return d


# ================== MQTT ==================
state = {"connected": False, "last": None, "count": 0, "last_at": None}
mqttc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                    client_id=f"fireguard-ml-{random.randint(0, 0xFFFFFF):06x}")


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        state["connected"] = True
        client.subscribe(T_SENSOR)
        log.info("MQTT terhubung, subscribe %s", T_SENSOR)
    else:
        log.error("MQTT gagal: %s", reason_code)


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    state["connected"] = False
    log.warning("MQTT terputus: %s (auto-reconnect)", reason_code)


def on_message(client, userdata, msg):
    t0 = time.time()
    try:
        d = normalize(json.loads(msg.payload.decode()))
        result = predict(d)
        out = {
            "device": d.get("device", "unknown"),
            **result,
            "input": {k: d.get(k) for k in ("temp", "hum", "ppm", "raw")},
            "latency_ms": int((time.time() - t0) * 1000),
            "ts": int(time.time() * 1000),
        }
        client.publish(T_ALARM, json.dumps(out), qos=0, retain=False)
        state.update(last=out, count=state["count"] + 1, last_at=time.time())
        log.info("sensor=%s -> level=%s (%.2f)", out["input"], result["level"], result["prob"])
    except Exception as e:  # jangan sampai thread MQTT mati
        log.exception("Gagal memproses pesan: %s", e)


mqttc.on_connect = on_connect
mqttc.on_disconnect = on_disconnect
mqttc.on_message = on_message
mqttc.reconnect_delay_set(min_delay=1, max_delay=15)


@asynccontextmanager
async def lifespan(app: FastAPI):
    mqttc.connect_async(MQTT_HOST, MQTT_PORT, keepalive=30)
    mqttc.loop_start()
    yield
    mqttc.loop_stop()
    mqttc.disconnect()


# ================== HTTP ==================
app = FastAPI(title="FireGuard ML", lifespan=lifespan)


class SensorIn(BaseModel):
    temp: float
    hum: float
    ppm: Optional[float] = None
    raw: Optional[float] = None


@app.get("/")
def root():
    return {"service": "fireguard-ml", "docs": "/docs", "health": "/health"}


@app.get("/health")
def health():
    return {
        "status": "ok",
        "mqtt_connected": state["connected"],
        "features": FEATURES,
        "base_topic": BASE_TOPIC,
        "predictions": state["count"],
        "last_prediction": state["last"],
        "seconds_since_last": None if state["last_at"] is None else round(time.time() - state["last_at"], 1),
    }


@app.post("/predict")
def predict_http(body: SensorIn):
    d = normalize(body.model_dump())
    if d.get("ppm") is None:
        raise HTTPException(400, "Isi minimal ppm atau raw")
    try:
        return predict(d)
    except KeyError as e:
        raise HTTPException(400, f"Fitur tidak tersedia: {e}")