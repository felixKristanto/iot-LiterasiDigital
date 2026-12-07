


import json
import logging
import os
import random
import time

import joblib
import numpy as np
import pandas as pd
import paho.mqtt.client as mqtt

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

log = logging.getLogger("fireguard-ml")

BASE_TOPIC = os.getenv(
    "BASE_TOPIC",
    "fireguard-felix-kristanto"
)

MQTT_HOST = os.getenv(
    "MQTT_HOST",
    "broker.hivemq.com"
)

MQTT_PORT = int(
    os.getenv("MQTT_PORT", "1883")
)

MODEL_PATH = os.getenv(
    "MODEL_PATH",
    "model.pkl"
)

SCALER_PATH = os.getenv(
    "SCALER_PATH",
    "scaler.pkl"
)



FEATURES = [
    "temperature",
    "humidity",
    "ppm"
]



LABEL_TO_LEVEL = {
    "normal": 0,
    "gas": 1,
    "kebakaran": 2
}



LABELS = {
    0: "aman",
    1: "gas",
    2: "api"
}


T_SENSOR = f"{BASE_TOPIC}/sensor"
T_ALARM = f"{BASE_TOPIC}/alarm"






if not os.path.exists(MODEL_PATH):
    raise FileNotFoundError(
        f"File model tidak ditemukan: {MODEL_PATH}"
    )

if not os.path.exists(SCALER_PATH):
    raise FileNotFoundError(
        f"File scaler tidak ditemukan: {SCALER_PATH}"
    )


model = joblib.load(MODEL_PATH)
scaler = joblib.load(SCALER_PATH)


log.info("Model berhasil dimuat: %s", type(model).__name__)
log.info("Fitur model: %s", FEATURES)
log.info("Kelas model: %s", list(model.classes_))
log.info("Scaler berhasil dimuat: %s", type(scaler).__name__)






def convert_label(c):
    if isinstance(c, (str, np.str_)):

        label = str(c).lower().strip()

        if label not in LABEL_TO_LEVEL:
            raise ValueError(
                f"Label model tidak dikenal: {label}"
            )

        level = LABEL_TO_LEVEL[label]

    else:
        level = int(c)

    if level not in LABELS:
        raise ValueError(
            f"Level model tidak valid: {level}"
        )

    return level






def predict(data: dict) -> dict:
    x = pd.DataFrame(
        [[
            float(data["temp"]),
            float(data["hum"]),
            float(data["ppm"])
        ]],
        columns=FEATURES
    )

    
    if not np.isfinite(x.to_numpy()).all():
        raise ValueError("Data sensor mengandung nilai tidak valid")

    
    x_scaled = scaler.transform(x)

    
    if hasattr(model, "predict_proba"):

        raw_probs = model.predict_proba(x_scaled)[0]

        
        classes = model.classes_

        
        probs = [0.0, 0.0, 0.0]

        for c, p in zip(classes, raw_probs):

            level_class = convert_label(c)

            probs[level_class] += float(p)

        
        level = int(np.argmax(probs))

        prob = probs[level]

    else:

        prediction = model.predict(x_scaled)[0]

        level = convert_label(prediction)

        probs = [0.0, 0.0, 0.0]

        probs[level] = 1.0

        prob = 1.0

    return {
        "level": level,
        "label": LABELS[level],
        "prob": round(prob, 4),
        "probs": [
            round(p, 4) for p in probs
        ]
    }






def normalize(d: dict) -> dict:
    if d.get("ppm") is None and d.get("raw") is not None:

        d["ppm"] = (
            float(d["raw"]) * (10000.0 / 4095.0)
        )

    if d.get("raw") is None and d.get("ppm") is not None:

        d["raw"] = (
            float(d["ppm"]) * (4095.0 / 10000.0)
        )

    return d






state = {
    "connected": False,
    "last": None,
    "count": 0,
    "last_at": None
}






mqttc = mqtt.Client(
    mqtt.CallbackAPIVersion.VERSION2,
    client_id=f"fireguard-ml-{random.randint(0, 0xFFFFFF):06x}"
)


def on_connect(client, userdata, flags, reason_code, properties):

    if reason_code == 0:

        state["connected"] = True

        client.subscribe(T_SENSOR)

        log.info(
            "MQTT terhubung, subscribe %s",
            T_SENSOR
        )

    else:

        state["connected"] = False

        log.error(
            "MQTT gagal terhubung: %s",
            reason_code
        )


def on_disconnect(
    client,
    userdata,
    disconnect_flags,
    reason_code,
    properties
):

    state["connected"] = False

    log.warning(
        "MQTT terputus: %s (auto-reconnect)",
        reason_code
    )






def on_message(client, userdata, msg):

    t0 = time.time()

    try:

        
        d = json.loads(
            msg.payload.decode("utf-8")
        )

        log.info("Data sensor diterima: %s", d)

        
        d = normalize(d)

        
        if d.get("ppm") is None:
            raise ValueError("Data ppm atau raw wajib tersedia")

        
        result = predict(d)

        
        out = {
            "device": d.get("device", "unknown"),

            **result,

            "input": {
                "temp": d.get("temp"),
                "hum": d.get("hum"),
                "ppm": d.get("ppm"),
                "raw": d.get("raw")
            },

            "latency_ms": int(
                (time.time() - t0) * 1000
            ),

            "ts": int(time.time() * 1000)
        }

        
        info = client.publish(
            T_ALARM,
            json.dumps(out),
            qos=0,
            retain=False
        )

        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(
                f"Gagal publish MQTT, kode: {info.rc}"
            )

        
        state.update(
            last=out,
            count=state["count"] + 1,
            last_at=time.time()
        )

        log.info(
            "PREDIKSI BERHASIL | input=%s | level=%s | label=%s | confidence=%.4f",
            out["input"],
            result["level"],
            result["label"],
            result["prob"]
        )

        log.info(
            "Hasil dikirim ke MQTT: %s",
            T_ALARM
        )

    except Exception as e:

        log.exception(
            "Gagal memproses pesan MQTT: %s",
            e
        )


mqttc.on_connect = on_connect
mqttc.on_disconnect = on_disconnect
mqttc.on_message = on_message

mqttc.reconnect_delay_set(
    min_delay=1,
    max_delay=15
)






@asynccontextmanager
async def lifespan(app: FastAPI):

    log.info("Memulai FireGuard ML Service...")

    mqttc.connect_async(
        MQTT_HOST,
        MQTT_PORT,
        keepalive=30
    )

    mqttc.loop_start()

    yield

    log.info("Menghentikan FireGuard ML Service...")

    mqttc.disconnect()
    mqttc.loop_stop()






app = FastAPI(
    title="FireGuard ML",
    description="Machine Learning API untuk klasifikasi kondisi ruangan",
    version="1.0.0",
    lifespan=lifespan
)






class SensorIn(BaseModel):

    temp: float = Field(
        ...,
        description="Temperatur dari sensor DHT22"
    )

    hum: float = Field(
        ...,
        description="Kelembapan dari sensor DHT22"
    )

    ppm: Optional[float] = Field(
        None,
        description="Kadar gas/asap MQ2"
    )

    raw: Optional[float] = Field(
        None,
        description="Nilai ADC mentah MQ2"
    )






@app.get("/")
def root():

    return {
        "service": "fireguard-ml",
        "status": "running",
        "docs": "/docs",
        "health": "/health"
    }






@app.get("/health")
def health():

    return {
        "status": "ok",

        "mqtt_connected": state["connected"],

        "mqtt_host": MQTT_HOST,

        "mqtt_port": MQTT_PORT,

        "base_topic": BASE_TOPIC,

        "sensor_topic": T_SENSOR,

        "alarm_topic": T_ALARM,

        "features": FEATURES,

        "model": type(model).__name__,

        "classes": [
            str(c) for c in model.classes_
        ],

        "predictions": state["count"],

        "last_prediction": state["last"],

        "seconds_since_last": (
            None
            if state["last_at"] is None
            else round(
                time.time() - state["last_at"],
                1
            )
        )
    }






@app.post("/predict")
def predict_http(body: SensorIn):

    d = normalize(
        body.model_dump()
    )

    if d.get("ppm") is None:

        raise HTTPException(
            status_code=400,
            detail="Isi minimal ppm atau raw"
        )

    try:

        result = predict(d)

        return {
            "success": True,
            **result,
            "input": {
                "temp": d["temp"],
                "hum": d["hum"],
                "ppm": d["ppm"],
                "raw": d.get("raw")
            }
        }

    except Exception as e:

        log.exception(
            "HTTP prediction gagal: %s",
            e
        )

        raise HTTPException(
            status_code=400,
            detail=str(e)
        )
