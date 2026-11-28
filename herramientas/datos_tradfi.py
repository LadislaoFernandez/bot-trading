"""Baja la lista de contratos de Binance Futuros y las velas de 1 hora de los contratos de mercados tradicionales
(oro, plata, acciones, índices). Lo corre el flujo datos_tradfi.yml y guarda todo en la carpeta datos_tradfi/."""
import io
import json
import os
import re
import sys
import time
import urllib.request
import zipfile
from datetime import datetime, timezone

OUT = sys.argv[1] if len(sys.argv) > 1 else "datos_tradfi"
os.makedirs(OUT, exist_ok=True)


def get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# 1) lista de contratos: probar varios lugares (desde EE.UU. la API principal suele estar bloqueada)
info = None
for url in ("https://fapi.binance.com/fapi/v1/exchangeInfo", "https://www.binance.com/fapi/v1/exchangeInfo",
            "https://demo-fapi.binance.com/fapi/v1/exchangeInfo", "https://testnet.binancefuture.com/fapi/v1/exchangeInfo"):
    try:
        info = json.loads(get(url))
        print("exchangeInfo de", url, len(info.get("symbols", [])), "símbolos")
        with open(os.path.join(OUT, "exchangeInfo.json"), "w") as f:
            json.dump(info, f)
        break
    except Exception as e:
        print("no:", url, type(e).__name__, str(e)[:120])

tradfi = []
if info:
    for s in info["symbols"]:
        tipo = s.get("underlyingType", ""); sub = s.get("underlyingSubType", [])
        if s.get("contractType") == "TRADIFI_PERPETUAL" or any("tradfi" in str(x).lower() for x in sub):
            tradfi.append(dict(symbol=s["symbol"], tipo=tipo, sub=sub, estado=s.get("status"),
                               inicio=s.get("onboardDate")))
    print("contratos no cripto:", len(tradfi))
    with open(os.path.join(OUT, "tradfi.json"), "w") as f:
        json.dump(tradfi, f)

# 2) lista de símbolos con velas en data.binance.vision (por si exchangeInfo no anduvo)
simbolos = set()
marcador = ""
while True:
    url = ("https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?delimiter=/&prefix=data/futures/um/monthly/"
           "klines/" + (f"&marker={marcador}" if marcador else ""))
    try:
        x = get(url).decode()
    except Exception as e:
        print("no se pudo listar data.binance.vision:", e)
        break
    nuevos = re.findall(r"<Prefix>data/futures/um/monthly/klines/([^/<]+)/</Prefix>", x)
    simbolos |= set(nuevos)
    if "<IsTruncated>true</IsTruncated>" in x and nuevos:
        marcador = f"data/futures/um/monthly/klines/{nuevos[-1]}/"
    else:
        break
print("símbolos con velas:", len(simbolos))
with open(os.path.join(OUT, "simbolos_vision.json"), "w") as f:
    json.dump(sorted(simbolos), f)

# 3) velas de 1 hora de los contratos tradicionales
# una muestra representativa: materias primas, índices (ETF) y las acciones más grandes
MUESTRA = ["XAUUSDT", "XAGUSDT", "XPTUSDT", "CLUSDT", "BZUSDT", "COPPERUSDT", "NATGASUSDT", "SPYUSDT", "QQQUSDT",
           "IWMUSDT", "NVDAUSDT", "TSLAUSDT", "AAPLUSDT", "MSFTUSDT", "AMZNUSDT", "METAUSDT", "GOOGLUSDT", "AMDUSDT",
           "MSTRUSDT", "COINUSDT", "PLTRUSDT", "TSMUSDT"]
elegidos = [s for s in MUESTRA if s in simbolos or any(x["symbol"] == s for x in tradfi)]
hoy = datetime.now(timezone.utc)
for sym in elegidos:
    filas = []
    for anio in (2025, 2026):
        for mes in range(1, 13):
            if (anio, mes) >= (hoy.year, hoy.month):
                break
            url = f"https://data.binance.vision/data/futures/um/monthly/klines/{sym}/1h/{sym}-1h-{anio}-{mes:02d}.zip"
            try:
                z = zipfile.ZipFile(io.BytesIO(get(url)))
            except Exception:
                continue
            for linea in z.read(z.namelist()[0]).decode().splitlines():
                p = linea.split(",")
                if p[0].isdigit():
                    filas.append([int(p[0]), float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5])])
    for dia in range(1, hoy.day):
        url = (f"https://data.binance.vision/data/futures/um/daily/klines/{sym}/1h/"
               f"{sym}-1h-{hoy.year}-{hoy.month:02d}-{dia:02d}.zip")
        try:
            z = zipfile.ZipFile(io.BytesIO(get(url)))
        except Exception:
            continue
        for linea in z.read(z.namelist()[0]).decode().splitlines():
            p = linea.split(",")
            if p[0].isdigit():
                filas.append([int(p[0]), float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5])])
    filas.sort()
    if filas:
        with open(os.path.join(OUT, f"{sym}.json"), "w") as f:
            json.dump(filas, f)
    print(sym, len(filas), "velas", datetime.utcfromtimestamp(filas[0][0] / 1000) if filas else "")
    time.sleep(0.2)
