"""Baja de data.binance.vision, para BTC, ETH y SOL: velas de 1 hora (con volumen comprador), métricas de 5 minutos
(interés abierto y proporción de cuentas largas/cortas) y financiamiento. Lo corre el flujo datos_rebote.yml y guarda
todo en la carpeta de salida, para simular estrategias sin depender de la red del entorno de desarrollo."""
import csv
import gzip
import io
import json
import os
import sys
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

OUT = sys.argv[1] if len(sys.argv) > 1 else "datos_rebote"
SIMBOLOS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
BASE = "https://data.binance.vision/data/futures/um/"
os.makedirs(OUT, exist_ok=True)


def zip_csv(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            b = r.read()
    except Exception:
        return None
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        txt = z.read(z.namelist()[0]).decode()
    filas = list(csv.reader(io.StringIO(txt)))
    if filas and not filas[0][0].replace(".", "").isdigit():
        filas = filas[1:]  # encabezado
    return filas


def meses(desde, hasta):
    y, m = desde
    while (y, m) <= hasta:
        yield f"{y}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


hoy = date.today()
ult_mes = (hoy.replace(day=1) - timedelta(days=1))
dias_mes = [hoy.replace(day=1) + timedelta(days=i) for i in range((hoy - hoy.replace(day=1)).days)]
pool = ThreadPoolExecutor(16)

for s in SIMBOLOS:
    # velas de 1 h: meses cerrados + días del mes en curso
    urls = [f"{BASE}monthly/klines/{s}/1h/{s}-1h-{m}.zip" for m in meses((2020, 1), (ult_mes.year, ult_mes.month))]
    urls += [f"{BASE}daily/klines/{s}/1h/{s}-1h-{d.isoformat()}.zip" for d in dias_mes]
    velas = {}
    for filas in pool.map(zip_csv, urls):
        for f in filas or []:
            t = int(f[0])
            t = t // 1000 if t > 10 ** 14 else t  # algunos archivos nuevos vienen en microsegundos
            velas[t] = [t, float(f[1]), float(f[2]), float(f[3]), float(f[4]), float(f[5]), float(f[9])]
    # métricas de 5 min (desde fines de 2021): la última de cada hora
    d0 = date(2021, 12, 1)
    urls = [f"{BASE}daily/metrics/{s}/{s}-metrics-{(d0 + timedelta(days=i)).isoformat()}.zip"
            for i in range((hoy - d0).days)]
    met = {}
    for filas in pool.map(zip_csv, urls):
        for f in filas or []:
            try:
                from datetime import datetime, timezone
                t = int(datetime.strptime(f[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() * 1000)
                h = t // 3600000 * 3600000
                met[h] = [float(x) if x else None for x in f[2:8]]  # oi, oi_valor, top_cuentas, top_posicion, global, taker
            except (ValueError, IndexError):
                pass
    # financiamiento
    urls = [f"{BASE}monthly/fundingRate/{s}/{s}-fundingRate-{m}.zip" for m in meses((2020, 1), (ult_mes.year, ult_mes.month))]
    fund = []
    for filas in pool.map(zip_csv, urls):
        for f in filas or []:
            try:
                fund.append([int(f[0]), float(f[2])])
            except (ValueError, IndexError):
                pass
    datos = dict(simbolo=s, velas=[velas[t] for t in sorted(velas)],
                 metricas={str(k): v for k, v in sorted(met.items())}, financiamiento=sorted(fund))
    with gzip.open(os.path.join(OUT, f"{s}.json.gz"), "wt") as f:
        json.dump(datos, f)
    print(s, "velas", len(velas), "métricas (horas)", len(met), "financiamiento", len(fund),
          "desde", velas and min(velas), "hasta", velas and max(velas))
