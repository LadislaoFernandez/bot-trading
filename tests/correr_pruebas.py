"""Pruebas del bot. Corren antes de cada publicación (GitHub Actions) y se pueden correr a mano:

    python tests/correr_pruebas.py

1. Simulado contra backtest: hora a hora, el bot da exactamente lo mismo que el backtest.
2. Piloto automático: el dinero cuadra, reequilibra una vez por día y la revisión mensual saca a la que falla.
3. Binance falso: en cada vela, las posiciones del bot coinciden con las de Binance y cada una tiene su stop.
4. Actualizador: reemplaza el código, respalda la versión anterior y no toca los datos del usuario.
Usa velas sintéticas (tests/datos), no necesita internet.
"""
import csv
import gzip
import importlib
import json
import os
import random
import shutil
import sys
import tempfile
import time

os.environ["BOT_SIN_SISTEMA"] = "1"
os.environ["BOT_SIN_RELAY"] = "1"  # nunca hablar con el servidor central real (avisos ni catálogo compartido)  # los servidores de prueba no tocan el firewall ni los paquetes del equipo
import zipfile

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
with gzip.open(os.path.join(RAIZ, "tests", "datos", "syn1h.json.gz"), "rt") as f:
    ROWS = json.load(f)
HIST = os.path.join(RAIZ, "tests", "datos", "historial_ejemplo.json")


def carpeta_nueva():
    d = tempfile.mkdtemp(prefix="bot_prueba_")
    os.chdir(d)
    return d


def modulos():
    import config as K
    import paper_trader as PT
    import live as L
    import backtest
    for m in (K, PT, L, backtest):
        importlib.reload(m)
    import config as K, paper_trader as PT, live as L, backtest  # noqa: E401
    return K, PT, L, backtest


def reloj_falso(PT, logs):
    clock = {"t": 0}
    PT.now_ms = lambda: clock["t"]
    PT.log = lambda m: logs.append(m)
    PT.fetch_recent = lambda ex, sym, tf, limit=1500: [r for r in ROWS if r[0] <= clock["t"]][-limit:]
    return clock


def prueba_backtest():
    carpeta_nueva()
    K, PT, L, backtest = modulos()
    PT.configurar_modo("simulado"); K.SYMBOLS = {"SYN": "x"}
    logs = []; clock = reloj_falso(PT, logs)
    st = PT.load_state()
    for k in range(3000, 4500):
        clock["t"] = ROWS[k][0] + 20000
        PT.step(None, st)
    _, res = backtest.run(ROWS[2999][0], ROWS[4499][0], {"SYN": ROWS})
    for k, (eq, *_r) in res.items():
        assert abs(st["sleeves"][k]["equity"] - eq) < 1e-6, (k, st["sleeves"][k]["equity"], eq)
    print("1) simulado = backtest:", {k: round(v[0], 4) for k, v in res.items()})


def prueba_auto():
    """Piloto: solo usa las estrategias base, reequilibra una vez por día en partes iguales sin perder un centavo, y la
    revisión mensual saca a una estrategia que falla 3 meses seguidos (y avisa)."""
    d = carpeta_nueva()
    with open(HIST, encoding="utf-8") as f:
        h = json.load(f)
    h["estrategias"]["TL"]["semestres"] = [-8.0, -4.0, 20.0, 15.0]   # perdió en los últimos 12 meses: falla
    h["estrategias"]["BREAKOUT"]["semestres"] = [9.0, 6.0, 12.0, -3.0]  # ganó: pasa
    with open(os.path.join(d, "historial_estrategias.json"), "w", encoding="utf-8") as f:
        json.dump(h, f)
    K, PT, L, backtest = modulos()
    import auto, alertas
    importlib.reload(alertas); importlib.reload(auto)
    PT.configurar_modo("simulado"); K.SYMBOLS = {"SYN": "x"}
    logs = []; clock = reloj_falso(PT, logs)
    PT.guardar_activas(["SUPERTREND"])  # lo manual no cuenta con el piloto encendido
    PT.guardar_auto(activo=True)
    st = PT.load_state()
    usadas, dentro_por_mes = set(), {}
    original = PT.aplicar_asignacion

    def revisar(st, act, asig=None):  # justo después de repartir: todo cuadra antes de operar
        tot0 = sum(v["equity"] for v in st["sleeves"].values()) + st.get("libre", 0.0)
        original(st, act, asig)
        tot = sum(v["equity"] for v in st["sleeves"].values()) + st["libre"]
        assert abs(tot - tot0) < 1e-6 and st["libre"] > -1e-9, (tot0, tot, st["libre"])
        objetivos = {kk: v for kk, v in (asig or {}).items() if v > 0}
        if st["auto"].get("reequilibrio_hora") != revisar.ultimo:  # recién reequilibrado: reparte lo que hay, ni más
            revisar.ultimo = st["auto"].get("reequilibrio_hora")
            assert sum(objetivos.values()) <= tot + 0.05, (sum(objetivos.values()), tot)
        if len(set(round(v, 2) for v in objetivos.values())) > 1:
            raise AssertionError(("partes distintas", objetivos))
    revisar.ultimo = None
    PT.aplicar_asignacion = revisar
    for k in range(3000, 6000):
        clock["t"] = ROWS[k][0] + 20000
        PT.step(None, st)
        usadas.update(st["efectivo"]["activas"]["SYN"])
        dentro_por_mes[st["auto"]["mes"]] = list(st["auto"]["dentro"])
    reeq = [l for l in logs if "reequilibrio diario" in l]
    dias = (ROWS[5999][0] - ROWS[3000][0]) / 86400000
    assert usadas <= {"BREAKOUT", "TL"} and "BREAKOUT" in usadas, usadas
    assert dias - 2 <= len(reeq) <= dias + 6, (len(reeq), dias)  # una vez por día (más si cambió la cartera)
    meses = sorted(dentro_por_mes)
    assert "TL" in dentro_por_mes[meses[1]] and "TL" not in dentro_por_mes[meses[2]], dentro_por_mes
    assert dentro_por_mes[meses[-1]] == ["BREAKOUT"], dentro_por_mes
    avisos = [a["titulo"] for a in alertas.listar()]
    assert any("deja de recibir dinero" in x for x in avisos) and any("falló la revisión" in x for x in avisos), avisos
    ops = list(csv.DictReader(open(K.TRADES_FILE, encoding="utf-8")))
    print(f"2) piloto automático: {len(ops)} operaciones, {len(reeq)} reequilibrios en {dias:.0f} días, "
          f"revisión mensual: {dentro_por_mes}")


def prueba_binance(semilla, auto=False):
    d = carpeta_nueva()
    shutil.copy(HIST, os.path.join(d, "historial_estrategias.json"))
    K, PT, L, backtest = modulos()
    from fake_binance import FakeBinance
    random.seed(semilla)
    rows2 = [[r[0], r[1] / 300, r[2] / 300, r[3] / 300, r[4] / 300] for r in ROWS]
    K.SYMBOLS = {"BTC": "BTC/USDT:USDT", "SOL": "SOL/USDT:USDT"}
    PT.configurar_modo("demo"); K.INITIAL_CAPITAL = 100.0; K.ESPERA_ORDEN_LIMITE = 60
    clock = {"t": 0}
    fake = FakeBinance({"BTC/USDT:USDT": ROWS, "SOL/USDT:USDT": rows2}, clock,
                       {"BTC/USDT:USDT": (100, 0.001), "SOL/USDT:USDT": (5, 0.01)})
    br = object.__new__(L.Broker); br.ex = fake; br.modo = "demo"; br.preparado = set()
    # en demo, velas y precios salen del mercado real (pub); a la cuenta demo (ex) solo van las órdenes
    class _Pub:
        fetch_ohlcv = lambda self, sym, tf, limit=None: [[0, 1, 2, 0.5, 1.5, 9]]
        fetch_order_book = lambda self, sym, n=5: {"bids": [[99.0, 1]], "asks": [[101.0, 1]]}
    class _Demo:
        def __getattr__(self, n):
            raise AssertionError(f"usó el mercado demo para {n}")
    b2 = object.__new__(L.Broker); b2.ex, b2.pub = _Demo(), _Pub()
    assert b2.velas("BTC/USDT:USDT") == [[0, 1, 2, 0.5, 1.5]] and b2.precio("BTC/USDT:USDT") == 100.0
    t_real, s_real = time.time, time.sleep
    time.time = lambda: clock["t"] / 1000
    time.sleep = lambda s: clock.__setitem__("t", clock["t"] + s * 1000)
    try:
        logs = []; PT.log = lambda m: logs.append(m)
        PT.guardar_activas(["BREAKOUT", "TL", "SUPERTREND"])
        if auto:
            PT.guardar_auto(activo=True)
        st = PT.load_state()
        import avisos as AV
        import servidor as SV  # al importarse se para en la carpeta del código: volver a la de la prueba
        os.chdir(d)
        vistos, avisados = os.path.join(d, "vistos.json"), []
        AV.nuevos(SV.eventos_operaciones("."), vistos)  # primera vez: no avisa nada
        for k in range(3000, 3600):
            fake.procesar_vela("BTC/USDT:USDT", ROWS[k - 1]); fake.procesar_vela("SOL/USDT:USDT", rows2[k - 1])
            clock["t"] = ROWS[k][0] + 20000
            L.step_live(br, st)
            clock["t"] += 600000  # ajuste de 10 minutos entre velas: mueve stops en Binance sin dejar huérfanos
            cierre = {"BTC/USDT:USDT": ROWS[k][4], "SOL/USDT:USDT": rows2[k][4]}  # precio a mitad de la vela
            br.precio = lambda sym: cierre[sym]
            L.ajustar_stops(br, st)
            del br.precio
            for a, sym in K.SYMBOLS.items():
                for lado in ("long", "short"):
                    q_bot = sum(v["pos"]["q"] for kk, v in st["sleeves"].items()
                                if kk.startswith(a + "_") and v["pos"] and v["pos"]["side"] == lado)
                    assert abs(q_bot - fake.pos.get((sym, lado), 0)) < 1e-6, (k, a, lado)
            for kk, v in st["sleeves"].items():
                if v["pos"]:
                    o = fake.orders.get(v["pos"].get("stop_id"))
                    assert o and o["status"] == "open", (k, kk, "sin stop")
            abiertos = [o for o in fake.orders.values() if o.get("stopord") and o["status"] == "open"]
            assert len(abiertos) == sum(1 for v in st["sleeves"].values() if v["pos"]), (k, "stops huérfanos")
            avisados += AV.nuevos(SV.eventos_operaciones("."), vistos)
        assert any("ajuste entre velas" in m for m in logs), "nunca movió un stop entre velas"
        import app_data as A_
        # stop ejecutado por Binance a mitad de hora: el control de cada 10 segundos lo anota enseguida
        abiertas = [kk for kk, v in st["sleeves"].items() if v["pos"]]
        if abiertas:
            kk = abiertas[-1]
            p = dict(st["sleeves"][kk]["pos"])
            o = fake.orders[p["stop_id"]]
            clock["t"] += 60000
            fake._fill(o["sym"], o["side"], o["q"], o["ps"], o["stop"]); o["status"] = "closed"
            n_logs = len(logs)
            clock["t"] += 10000
            assert L.controlar_posiciones(br, st) == 1
            assert st["sleeves"][kk]["pos"] is None, "el control de posiciones no anotó el stop ejecutado"
            assert L.controlar_posiciones(br, st) == 0  # ya coincide: no anota de nuevo
            assert any("ejecutó el stop" in m for m in logs[n_logs:])
            for a_, sym_ in K.SYMBOLS.items():  # el bot y Binance vuelven a coincidir
                for lado in ("long", "short"):
                    q_bot = sum(v["pos"]["q"] for k_, v in st["sleeves"].items()
                                if k_.startswith(a_ + "_") and v["pos"] and v["pos"]["side"] == lado)
                    assert abs(q_bot - fake.pos.get((sym_, lado), 0)) < 1e-6, (a_, lado)
            ops_ = A_.operaciones(".")
            assert any(abs(x["salida"] - o["stop"]) / o["stop"] < 0.01 for x in ops_[-3:] + ops_[:3]), "no quedó la operación"
        # botón "Cerrar ahora": cierra solo esa posición y cancela solo su stop
        abiertas = [kk for kk, v in st["sleeves"].items() if v["pos"]]
        if abiertas:
            kk = abiertas[0]
            p = dict(st["sleeves"][kk]["pos"])
            sym = K.SYMBOLS[kk.split("_", 1)[0]]
            antes = fake.pos.get((sym, p["side"]), 0)
            L.cerrar_una(br, st, kk)
            assert st["sleeves"][kk]["pos"] is None
            assert abs(fake.pos.get((sym, p["side"]), 0) - (antes - p["q"])) < 1e-6
            assert fake.orders[p["stop_id"]]["status"] != "open", "quedó el stop de la posición cerrada"
            otras = [v for v in st["sleeves"].values() if v["pos"]]
            assert all(fake.orders[v["pos"]["stop_id"]]["status"] == "open" for v in otras), "canceló stops de otras"
            try:
                L.cerrar_una(br, st, kk)
                raise AssertionError("cerró dos veces la misma posición")
            except ValueError:
                pass
        n = L.cerrar_todo(br, st)
        assert not {k: v for k, v in fake.pos.items() if v > 1e-9}
        avisados += AV.nuevos(SV.eventos_operaciones("."), vistos)
        # notificaciones del celular: un aviso por cada apertura y por cada cierre, sin repetir
        import app_data as A
        ops = A.operaciones(".")
        ids = [e["id"] for e in avisados]
        assert len(ids) == len(set(ids)), "aviso repetido"
        assert sum(e["tipo"] == "cierra" for e in avisados) == len(ops), (len(avisados), len(ops))
        assert {e["id"] for e in avisados if e["tipo"] == "abre"} == {f"a|{o['activo']}|{o['clave']}|{o['entrada_t']}" for o in ops}
        assert all(AV.texto(e, "Demo")[0] for e in avisados)
        assert not AV.nuevos(SV.eventos_operaciones("."), vistos)
        # aviso de app nueva: una sola vez por versión, y sin borrar los avisos ya vistos
        assert AV.version_nueva("1.13", "1.12") and not AV.version_nueva("1.12", "1.12") and not AV.version_nueva("1.12", None)
        # push por Firebase (con un Firebase falso): un aviso por operación nueva y uno por versión nueva de la app
        import push as PU

        class FbFalso:
            def __init__(self): self.enviados, self.datos = [], {}
            def enviar(self, token, titulo, cuerpo, etiqueta=None, datos=False):
                self.datos[token] = datos
                self.enviados.append((token, titulo)); return "invalido" if token == "viejo" else "ok"
        fb = FbFalso()
        PU.registrar("cel", "1.12"); PU.registrar("viejo", "1.12")
        assert PU.ciclo(fb, SV.eventos_operaciones("."), "Demo", "1.12") == 0 and not fb.enviados  # primera vez: marca
        assert PU.ciclo(fb, SV.eventos_operaciones("."), "Demo", "1.13") == 0
        assert [x for x in fb.enviados if x[0] == "cel"] == [("cel", "Hay una versión nueva de la app (1.13)")]
        assert "viejo" not in PU.tokens()  # el token que ya no sirve se borra
        PU.ciclo(fb, SV.eventos_operaciones("."), "Demo", "1.13")
        assert len([x for x in fb.enviados if x[0] == "cel"]) == 1  # la versión se avisa una sola vez
        # la app nueva recibe el aviso como datos (lo arma expandible); la vieja, como notificación común
        PU.registrar("nuevo", PU.VERSION_EXPANDIBLE)
        PU.ciclo(fb, SV.eventos_operaciones("."), "Demo", "9.9")
        assert fb.datos.get("nuevo") is True and fb.datos.get("cel") is False, fb.datos
        assert PU.expandible("1.50") and not PU.expandible("1.45") and not PU.expandible(None)
        PU.quitar("nuevo")
        # lo que se le manda a Google: como datos (sin "notification") o como notificación común
        import urllib.request as _ur
        envios, urlopen_real = [], _ur.urlopen

        class _Resp:
            def read(self): return b"{}"
        _ur.urlopen = lambda req, timeout=None: (envios.append(json.loads(req.data)), _Resp())[1]
        try:
            f2 = object.__new__(PU.Firebase); f2.proyecto, f2._token, f2._vence = "p", "tk", time.time() + 9999
            assert f2.enviar("t", "Título", "Cuerpo largo", "a|ETH", datos=True) == "ok"
            assert f2.enviar("t", "Título", "Cuerpo largo", "a|ETH") == "ok"
        finally:
            _ur.urlopen = urlopen_real
        m1, m2 = envios[0]["message"], envios[1]["message"]
        assert "notification" not in m1 and m1["data"] == {"titulo": "Título", "cuerpo": "Cuerpo largo", "etiqueta": "a|ETH"}
        assert m1["android"]["priority"] == "high" and m2["notification"]["body"] == "Cuerpo largo"
        txt = "\n".join(logs)
        print(f"3) Binance falso (semilla {semilla}{', modo automático' if auto else ''}): {txt.count('abrió')} aperturas, "
              f"{txt.count('Binance ejecutó el stop')} stops ejecutados, cerrar todo cerró {n}; todo coincide; "
              f"{len(avisados)} avisos al celular, uno por apertura y por cierre")
    finally:
        time.time, time.sleep = t_real, s_real


def prueba_breakeven():
    import engine as E
    S = E.STRATS["BREAKOUT"]
    p = dict(side="long", e=100.0, stop=98.0, atr0=1.0)
    E.asegurar_ganancia(S, p, 101.9, 1.0); assert p["stop"] == 98.0  # todavía no llegó a 2 ATR
    E.asegurar_ganancia(S, p, 102.0, 1.0); assert abs(p["stop"] - 100.08) < 1e-9  # entrada + comisiones
    E.asegurar_ganancia(S, p, 100.5, 1.0); assert abs(p["stop"] - 100.08) < 1e-9  # nunca vuelve atrás
    c = dict(side="short", e=100.0, stop=102.0)  # posición vieja sin atr0: usa el ATR actual
    E.asegurar_ganancia(S, c, 97.0, 1.5); assert abs(c["stop"] - 99.92) < 1e-9
    q = dict(side="long", e=100.0, stop=98.0, atr0=1.0)
    E.asegurar_ganancia(E.STRATS["CRUCE"], q, 110.0, 1.0); assert q["stop"] == 98.0  # Cruce no usa breakeven


def prueba_stop_10min():
    """Ajuste del stop entre cierres de vela: mismas reglas, solo si se mueve más del 0,1 %, y en modo simulado el stop
    movido se controla con las velas de 5 minutos."""
    import engine as E
    import paper_trader as PT
    S = E.STRATS["BREAKOUT"]
    p = dict(side="long", e=100.0, stop=98.0, atr0=1.0)
    assert E.stop_seguido(S, p, 105.0, 1.0) == 102.0 and p["stop"] == 98.0  # trailing a 3 ATR; no toca p
    assert abs(E.stop_seguido(S, p, 102.5, 1.0) - 100.08) < 1e-9  # breakeven a +2 ATR
    assert E.stop_seguido(S, dict(p, stop=103.0), 101.0, 1.0) == 103.0  # nunca retrocede
    log, csv = PT.log, PT.append_csv
    PT.log, PT.append_csv = (lambda *a, **k: None), (lambda *a, **k: None)
    try:
        st = dict(atr={"BTC": 1.0, "ETH": 1.0}, sleeves={
            "BTC_BREAKOUT": dict(equity=100.0, pending=None, pos=dict(side="long", e=100.0, stop=98.0, atr0=1.0, q=1.0, t=0)),
            "ETH_TL": dict(equity=100.0, pending=None, pos=dict(side="short", e=100.0, stop=102.0, atr0=1.0, q=1.0, t=0)),
            "SOL_BREAKOUT": dict(equity=100.0, pending=None, pos=None)})
        precio = {"BTC": 101.0, "ETH": 100.05}
        pedidos = []
        assert PT.mover_stops(st, precio.get, lambda k, q, n: pedidos.append((k, n)) or True) == 0  # no hay cambio
        precio["BTC"] = 101.05  # 98,05: menos del 0,1 % de la entrada → no se manda
        assert PT.mover_stops(st, precio.get, lambda k, q, n: True) == 0
        precio["BTC"] = 104.0
        assert PT.mover_stops(st, precio.get, lambda k, q, n: pedidos.append((k, n)) or True) == 1
        assert pedidos == [("BTC_BREAKOUT", 101.0)] and st["sleeves"]["BTC_BREAKOUT"]["pos"]["stop"] == 101.0
        precio["BTC"] = 106.0  # Binance no aceptó la orden: el stop queda como estaba
        assert PT.mover_stops(st, precio.get, lambda k, q, n: False) == 0
        assert st["sleeves"]["BTC_BREAKOUT"]["pos"]["stop"] == 101.0

        # simulado: la vela de 5 minutos que toca el stop movido cierra la posición a ese precio
        h0 = 1_700_000_000_000 // 3600000 * 3600000
        st["last_bar"] = {"BTC": h0 - 3600000, "ETH": h0 - 3600000, "SOL": h0 - 3600000}

        class Ex:
            def fetch_ohlcv(self, sym, tf, limit=0):
                if sym.startswith("BTC"):
                    return [[h0, 103, 104, 102, 103.5, 1], [h0 + 300000, 103.5, 103.6, 100.9, 101.2, 1],
                            [h0 + 600000, 101, 101.5, 100.5, 101, 1]]
                return [[h0, 100, 100.2, 99.9, 100, 1]]
        ahora = PT.now_ms
        PT.now_ms = lambda: h0 + 900000
        try:
            PT.revisar_stops_5m(Ex(), st)
        finally:
            PT.now_ms = ahora
        assert st["sleeves"]["BTC_BREAKOUT"]["pos"] is None, "el stop movido a 101 se tocó con el mínimo de 100,9"
        assert 100.5 < st["sleeves"]["BTC_BREAKOUT"]["equity"] < 101.1, st["sleeves"]["BTC_BREAKOUT"]["equity"]
        assert st["sleeves"]["ETH_TL"]["pos"] is not None  # el máximo de 100,2 no llega al stop de 102
        assert st["control_5m"]["BTC"] == h0 + 660000  # velas de 1 minuto: hasta el final de la última revisada
    finally:
        PT.log, PT.append_csv = log, csv


def prueba_tope_aportado():
    """El dinero aportado no puede pasar de lo ya aportado más la plata de la cuenta que el bot no usa."""
    import json
    import tempfile
    import config as K
    import paper_trader as PT
    import servidor as SV
    modo, archivo = K.MODO, K.STATE_FILE
    d = tempfile.mkdtemp()

    class Br:
        modo = "demo"

        def __init__(self, total):
            self.total = total

        def saldo(self):
            return dict(total=self.total, libre=self.total, usado=0.0)
    try:
        K.MODO, K.STATE_FILE = "demo", os.path.join(d, "estado.json")
        assert SV.tope_aportado(Br(1000.0)) == 1000.0  # todavía no operó: toda la cuenta
        st = PT.load_state()
        st.update(capital_inicial=300.0, aportes=0.0, libre=7.0)
        st["sleeves"] = {"BTC_BREAKOUT": dict(equity=160.0, pos=None, pending=None),
                         "ETH_TL": dict(equity=150.0, pos=None, pending=None)}
        with open(K.STATE_FILE, "w") as f:
            json.dump(st, f)
        assert SV.tope_aportado(Br(1000.0)) == 983.0  # 300 aportados + (1000 de la cuenta - 317 del bot)
        assert SV.tope_aportado(Br(317.0)) == 300.0  # la cuenta es solo del bot: no se puede subir
        assert SV.tope_aportado(Br(250.0)) == 300.0  # nunca obliga a bajar lo aportado
    finally:
        K.MODO, K.STATE_FILE = modo, archivo


def prueba_curva_resultado():
    """El gráfico del Resumen muestra lo que ganó o perdió el bot: aportar o sacar plata no lo mueve."""
    import tempfile
    import app_data as A
    import config as K
    d = tempfile.mkdtemp()

    def escribir(filas, con_base=True):
        with open(os.path.join(d, K.EQUITY_FILE), "w", encoding="utf-8") as f:
            f.write("hora,total" + (",base" if con_base else "") + "\n")
            for i, fila in enumerate(filas):
                f.write(f"2026-11-01 {i:02d}:00," + ",".join(str(x) for x in fila) + "\n")
    # con lo aportado anotado: +5, aporta 200, -5, saca 200, +3
    escribir([(300, 300), (305, 300), (505, 500), (500, 500), (300, 300), (303, 300)])
    assert [r for _, r, _ in A.curva_resultado(d)] == [0, 5, 5, 0, 0, 3]
    assert [v for _, _, v in A.curva_resultado(d)] == [300, 305, 505, 500, 300, 303]
    # filas viejas sin lo aportado: un salto de más del 10 % en una hora es un aporte o retiro
    escribir([(300,), (310,), (510,), (505,), (305,)], con_base=False)
    assert [r for _, r, _ in A.curva_resultado(d)] == [0, 10, 10, 5, 5]
    # filas viejas y después nuevas: el último punto queda exacto (saldo menos lo aportado)
    with open(os.path.join(d, K.EQUITY_FILE), "w", encoding="utf-8") as f:
        f.write("hora,total,base\n2026-11-01 00:00,300,\n2026-11-01 01:00,290,\n2026-11-01 02:00,600,600\n")
    assert [r for _, r, _ in A.curva_resultado(d)] == [10, 0, 0]
    assert A.curva_resultado(tempfile.mkdtemp()) == []
    # período del gráfico: el resultado se mide desde el inicio del tramo; arrastrar mueve el tramo hacia atrás
    import avisos as AV
    todos = [(h * 3600, float(h), 300.0 + h) for h in range(100)]  # +1 por hora
    ini, fin, pts = AV.ventana_resultado(todos, 24 * 3600)
    assert (ini, fin) == (75 * 3600, 99 * 3600) and pts[0][1] == 1.0 and pts[-1][1] == 25.0, pts[:2]
    ini, fin, pts = AV.ventana_resultado(todos, 24 * 3600, fin=50 * 3600)
    assert (ini, fin) == (26 * 3600, 50 * 3600) and pts[-1][1] == 25.0 and pts[-1][2] == 350.0
    assert AV.ventana_resultado(todos, 24 * 3600, fin=0)[0] == 0  # no se va más atrás que el principio
    assert AV.ventana_resultado(todos, 30 * 86400)[:2] == (0, 99 * 3600)  # historia más corta: toda


def prueba_cerrar_simulada():
    """Modo simulado: "Cerrar ahora" cierra la posición al precio actual y la anota como cierre manual."""
    import paper_trader as PT
    log, csv = PT.log, PT.append_csv
    anotadas = []
    PT.log, PT.append_csv = (lambda *a, **k: None), (lambda f, filas, cols: anotadas.extend(filas))
    guardar = PT.save_state
    PT.save_state = lambda st: None
    try:
        st = dict(sleeves={"BTC_BREAKOUT": dict(equity=100.0, pending=None,
                                                pos=dict(side="short", e=100.0, stop=104.0, atr0=1.0, q=1.0, t=0))})

        class Ex:
            def fetch_ticker(self, sym):
                return {"last": 95.0}
        pnl = PT.cerrar_simulada(Ex(), st, "BTC_BREAKOUT")
        assert 4.5 < pnl < 5.0, pnl  # vendió a 100, recompra a 95 menos comisiones
        assert st["sleeves"]["BTC_BREAKOUT"]["pos"] is None and anotadas[0]["motivo"] == "cierre_manual"
        try:
            PT.cerrar_simulada(Ex(), st, "BTC_BREAKOUT")
            raise AssertionError("cerró dos veces")
        except ValueError:
            pass
    finally:
        PT.log, PT.append_csv, PT.save_state = log, csv, guardar


def prueba_protecciones():
    """Protecciones del servidor: tope de conexiones simultáneas y reglas del sistema (sin tocar el equipo real)."""
    import threading
    import servidor as SV
    # tope de conexiones: con el cupo lleno, la siguiente se cierra al instante
    srv = SV.ServidorTLS.__new__(SV.ServidorTLS)
    srv.cupo = threading.BoundedSemaphore(2)
    soltar, atendidas = threading.Event(), []
    srv.process_request_thread = lambda req, dire: (atendidas.append(req), soltar.wait(5))

    class Sock:
        cerrado = False

        def close(self):
            self.cerrado = True
    socks = [Sock() for _ in range(3)]
    for s_ in socks:
        srv.process_request(s_, ("1.2.3.4", 1))
    time.sleep(0.2)
    assert len(atendidas) == 2 and socks[2].cerrado and not socks[0].cerrado
    soltar.set(); time.sleep(0.2)
    otro = Sock(); srv.process_request(otro, ("1.2.3.4", 1)); time.sleep(0.2)
    assert otro in atendidas, "al liberarse el cupo no volvió a atender"
    # reglas del sistema: la primera vez las agrega; la segunda no cambia nada
    puestas, cmds = set(), []

    def ejecutar(cmd):
        cmds.append(cmd)
        if cmd[:2] == ["iptables", "-C"]:
            return tuple(cmd[3:]) in puestas
        if cmd[:2] == ["iptables", "-I"]:
            puestas.add(tuple(cmd[4:])); return True
        if cmd[:2] == ["dpkg", "-s"] or cmd[0] == "grep":
            return any("unattended" in " ".join(c) and "install" in c for c in cmds[:-1])
        return True
    hechos = SV.proteger_sistema(8443, ejecutar)
    assert set(hechos) == {"SSH cerrado", "límite de conexiones abiertas por IP", "límite de conexiones nuevas por IP",
                           "actualizaciones automáticas de seguridad"}, hechos
    assert any("--dport" in c and "22" in c and "DROP" in c for c in puestas)
    assert SV.proteger_sistema(8443, ejecutar) == [], "la segunda vez no tiene que cambiar nada"
    try:
        SV.proteger_sistema(8443, lambda cmd: False)
        raise AssertionError("sin sudo tendría que avisar")
    except PermissionError:
        pass


def prueba_reglas():
    prueba_breakeven()
    prueba_protecciones()
    prueba_cerrar_simulada()
    prueba_curva_resultado()
    prueba_tope_aportado()
    prueba_stop_10min()
    import engine as E
    import reglas as R
    from equivalentes import EQUIVALENTES
    for esc in (1, 1 / 300):
        rr = [[r[0], r[1] * esc, r[2] * esc, r[3] * esc, r[4] * esc] for r in ROWS]
        D = E.prepare(rr, 3600000, 4 * 3600000)
        for k, d in EQUIVALENTES.items():
            assert not R.validar(d), (k, R.validar(d))
            E.STRATS[d["id"]] = R.compilar(d)
            res = []
            for s in (k, d["id"]):
                sl = E.Sleeve(s, 0.03, 10, 0.0002, 0, 100.0); n = 0
                for i in range(1, D["n"]):
                    sl.on_bar(D, i); n += len(sl.closed); sl.closed = []
                res.append((round(sl.equity, 9), n))
            assert res[0] == res[1], (k, res)
            del E.STRATS[d["id"]]
            R.explicar(d, D, D["n"] - 1); R.describir(d)
    assert R.validar({"id": "x", "entrada": [{"a": "NOEXISTE", "op": ">", "b": 1}]})
    assert R.validar({"id": "../x", "entrada": [{"a": "C", "op": ">", "b": "EMA200"}]})
    print("5) estrategias como datos: las 6 originales escritas como datos dan exactamente lo mismo que las de código")


def prueba_laboratorio():
    d = carpeta_nueva()
    import catalogo
    import engine as E
    import laboratorio as L
    import reglas as R
    os.chdir(d)
    ahora = int(time.time() * 1000)
    off = ahora - ROWS[-1][0]
    Ds = {}
    for k, esc in (("A", 1), ("B", 1 / 300), ("C", 1 / 20)):
        rr = [[r[0] + off, r[1] * esc, r[2] * esc, r[3] * esc, r[4] * esc] for r in ROWS]
        Ds[k] = R.completar(E.prepare(rr, 3600000, 4 * 3600000))
    L.DESDE = time.strftime("%Y-%m-%d", time.gmtime(Ds["A"]["T"][300] / 1000))
    L.CORTE = time.strftime("%Y-%m-%d", time.gmtime(Ds["A"]["T"][3500] / 1000))
    nuevas = L.correr(0.15, semilla=1, Ds=Ds, log=lambda m: None)
    assert nuevas and len(nuevas) <= L.MAX_NUEVAS, len(nuevas)
    assert len({n["_familia"] for n in nuevas}) == len(nuevas)
    for n in nuevas:
        assert not R.validar(n) and n["validacion"]["prueba"]["pf"] >= L.PF_PRUEBA
        assert n["estado"] == "observacion" and n["observacion"]["desde"] == Ds["A"]["T"][-1] and n["examen"]
    # catálogo compartido: otro bot recibe estas candidatas, las examina con sus datos y sigue su observación
    hub = {}
    enviadas = [L._para_compartir(n) for n in nuevas]
    L.fusionar_catalogo(hub, enviadas)
    malas = [dict(enviadas[0], regla=dict(enviadas[0]["regla"], stop_atr=99)),  # fuera de rango: no entra al catálogo
             dict(enviadas[0], desde="ayer")]
    L.fusionar_catalogo(hub, malas)
    assert len(hub) == len(nuevas), hub.keys()
    floja = dict(enviadas[0], regla=dict(enviadas[0]["regla"], entrada=[{"a": "RSI14", "op": ">", "b": 101}]),
                 familia="zzz")  # válida pero nunca opera: no aprueba el examen
    L.fusionar_catalogo(hub, [floja])
    d2 = carpeta_nueva(); os.chdir(d2)
    llegaron = L.compartir(Ds, log=lambda m: None, intercambio=lambda env: list(hub.values()))
    assert {x["_firma"] for x in llegaron} == {n["_firma"] for n in nuevas}, (llegaron, nuevas)
    for x in llegaron:
        assert x["origen"] == "compartida" and x["observacion"]["desde"] == Ds["A"]["T"][-1]  # mismo inicio que allá
        assert x["validacion"]["prueba"]["desde"] == L.CORTE
    assert L.firma(floja["regla"]) in json.load(open(L.PROBADAS))  # la que no aprobó queda anotada
    assert not L.compartir(Ds, log=lambda m: None, intercambio=lambda env: list(hub.values()))  # no repite ni reexamina
    # vuelta horaria sin nada nuevo: termina sin bajar velas ni marcar el laboratorio como ocupado
    velas_antes, L.velas = L.velas, lambda *a, **k: (_ for _ in ()).throw(AssertionError("bajó velas sin necesidad"))
    try:
        assert L.solo_compartir(log=lambda m: None, intercambio=lambda env: list(hub.values())) == []
        assert not L._estado().get("corriendo") and L._estado().get("compartido")
    finally:
        L.velas = velas_antes
    assert len(L._pendientes(list(hub.values()))) == 0
    os.chdir(d)
    raiz_antes = catalogo.RAIZ
    try:
        catalogo.RAIZ = d
        catalogo.guardar_propia(nuevas[0])
        strats, nombres = {}, {}
        catalogo.cargar(strats, nombres)
        assert nuevas[0]["id"] in strats and catalogo.DEFINICIONES[nuevas[0]["id"]]["_origen"] == "mis_estrategias"
        catalogo.quitar_propia(nuevas[0]["id"])
    finally:
        catalogo.RAIZ = raiz_antes
        catalogo.cargar({}, {})
    otra = L.correr(0.1, semilla=1, Ds=Ds, log=lambda m: None)  # no repite lo ya propuesto
    assert not {n["_familia"] for n in otra} & {n["_familia"] for n in nuevas}
    # observación: a los 90 días se decide sola (asciende al piloto o se descarta), sin dinero
    import alertas, archivos
    raiz_antes = catalogo.RAIZ
    try:
        catalogo.RAIZ = d
        for n in nuevas:
            p_ = os.path.join("candidatas", n["id"] + ".json")
            dd = json.load(open(p_, encoding="utf-8"))
            dd["observacion"]["desde"] = Ds["A"]["T"][-1] - 100 * 86400000
            json.dump(dd, open(p_, "w", encoding="utf-8"))
        asc, desc = L.revisar_observacion(Ds, log=lambda m: None)
        assert sorted(asc + desc) == sorted(n["id"] for n in nuevas), (asc, desc)
        for x in asc:
            assert os.path.exists(os.path.join(d, "mis_estrategias", x + ".json"))
            assert x in archivos.leer_json("ajustes.json", {})["piloto_extra"]
        for x in desc:
            assert os.path.exists(os.path.join("candidatas", "descartadas", x + ".json"))
        quedan = {f[:-5] for f in os.listdir("candidatas") if f.startswith("LAB_")}
        assert not quedan & {n["id"] for n in nuevas} and quedan == {n["id"] for n in otra}, quedan  # las nuevas siguen en observación
        avisos = [a["titulo"] for a in alertas.listar()]
        assert len([a for a in avisos if "entra al piloto" in a or "se descartó" in a]) == len(nuevas), avisos
    finally:
        catalogo.RAIZ = raiz_antes
        catalogo.cargar({}, {})
    print(f"6) laboratorio: {len(nuevas)} candidatas aprobaron el examen, sin repetir familias; a los 3 meses de "
          f"observación {len(asc)} entró al piloto y {len(desc)} se descartó")


def prueba_reparto():
    import auto
    importlib.reload(auto)
    minimo = lambda k, a: {"BTC": 60, "ETH": 9, "SOL": 3}[a]
    m, afuera = auto.repartir(360, ["BTC_TL", "BTC_BREAKOUT", "ETH_TL", "ETH_BREAKOUT", "SOL_TL", "SOL_BREAKOUT"], minimo)
    assert set(m.values()) == {60.0} and not afuera, m
    m, afuera = auto.repartir(250, ["BTC_TL", "BTC_BREAKOUT", "ETH_TL", "ETH_BREAKOUT", "SOL_TL", "SOL_BREAKOUT"], minimo)
    assert set(afuera) == {"BTC_TL", "BTC_BREAKOUT"} and all(abs(v - 62.5) < 0.01 for v in m.values()), (m, afuera)
    m, afuera = auto.repartir(100, ["BTC_TL"], minimo)
    assert m == {"BTC_TL": 100.0}
    m, afuera = auto.repartir(30, ["BTC_TL"], minimo)
    assert m == {} and afuera == ["BTC_TL"]
    import mercado as M
    h = {"estrategias": {"A": {"semestres": [5, -2, 10, 10]}, "B": {"semestres": [-5, 2, 10, 10]}, "C": {"semestres": [5, 5]}}}
    assert M.califica(h, "A")[0] is True and M.califica(h, "B")[0] is False and M.califica(h, "C")[0] is None
    # una estrategia que entra al piloto (del laboratorio) empieza en uso, y una que se quitó sale sin romper nada
    importlib.reload(auto)
    auto.base = lambda: ["BREAKOUT", "TL", "CRUCE"]
    st = {"sleeves": {}, "libre": 300.0, "capital_inicial": 300.0, "aportes": 0.0,
          "auto": {"dentro": ["BREAKOUT", "TL", "VIEJA"], "conocidas": ["BREAKOUT", "TL", "VIEJA"], "racha": {}}}
    act, asig = auto.plan(st, None)
    import config as K_
    assert st["auto"]["dentro"] == ["BREAKOUT", "TL", "CRUCE"] and len(asig) == 3 * len(K_.SYMBOLS), (st["auto"]["dentro"], asig)
    # una parte que quedó afuera por el mínimo vuelve en la revisión de la hora siguiente, sin esperar al otro día
    from datetime import datetime as _dt
    req = {"BTC": 60.0}
    minimo2 = lambda k, a: req.get(a, 3)
    st = {"sleeves": {}, "libre": 200.0, "capital_inicial": 200.0, "aportes": 0.0,
          "auto": {"dentro": ["BREAKOUT", "TL"], "conocidas": ["BREAKOUT", "TL", "CRUCE"], "racha": {}}}
    auto.base = lambda: ["BREAKOUT", "TL"]
    auto.revisar = lambda *a, **k: False
    h1 = _dt(2026, 12, 4, 1)
    act, asig = auto.plan(st, None, minimo2, ahora=h1)
    assert st["auto"]["afuera"] == ["BTC_BREAKOUT"], st["auto"]
    act, asig = auto.plan(st, None, minimo2, ahora=h1.replace(hour=2))  # sigue sin llegar: no toca nada
    assert st["auto"]["afuera"] == ["BTC_BREAKOUT"]
    req["BTC"] = 45.0  # BTC se calmó
    act, asig = auto.plan(st, None, minimo2, ahora=h1.replace(hour=3))
    assert not st["auto"]["afuera"] and len(asig) == 2 * len(K_.SYMBOLS) and "BREAKOUT" in act["BTC"], (st["auto"], act)
    importlib.reload(auto)
    print("7) reparto en partes iguales y revisión: respeta el mínimo de Binance y juzga solo con 2 años de historial")


def prueba_claves_desde_app():
    """La app carga las claves de Binance y cambia el modo: la privada Ed25519 se genera y queda en el servidor."""
    d = carpeta_nueva()
    import servidor as SV
    os.chdir(d)
    import live as L
    import paper_trader as PT
    import claves as CL

    class BrokerFalso:
        def __init__(self, modo, key, secret):
            assert key == "API-KEY-DE-PRUEBA" and "PRIVATE KEY" in secret  # la privada nunca vino de la app
        def saldo(self): return {"total": 5000.0, "libre": 5000.0, "usado": 0.0}
        def restricciones(self): return {"futuros": True, "retiros": False, "ip": True}
    orig, L.Broker = L.Broker, BrokerFalso
    try:
        SV.guardar_config({"ip": "203.0.113.5", "puerto": 8443, "token": "x", "huella": "y"})
        srv = SV.Servicio.__new__(SV.Servicio); srv.cache = None
        reinicios = []
        srv.reiniciar = lambda: reinicios.append(1)
        try:
            srv.accion({"accion": "cambiar_modo", "modo": "demo"}); assert False, "sin claves no debe dejar"
        except ValueError:
            pass
        r1 = srv.accion({"accion": "claves_iniciar", "modo": "demo"})
        assert "BEGIN PUBLIC KEY" in r1["publica"] and r1["ip"] == "203.0.113.5"
        assert srv.accion({"accion": "claves_iniciar", "modo": "demo"})["publica"] == r1["publica"]  # misma clave
        r2 = srv.accion({"accion": "claves_completar", "modo": "demo", "api_key": "API-KEY-DE-PRUEBA"})
        assert r2["saldo"]["libre"] == 5000.0 and CL.hay("demo")
        assert srv.accion({"accion": "cambiar_modo", "modo": "demo"}) == "ok" and reinicios
        assert PT.leer_ajustes()["modo"] == "demo"
        srv.accion({"accion": "claves_iniciar", "modo": "real"})
        srv.accion({"accion": "claves_completar", "modo": "real", "api_key": "API-KEY-DE-PRUEBA"})
        try:
            srv.accion({"accion": "cambiar_modo", "modo": "real"}); assert False, "real sin escribir REAL"
        except ValueError:
            pass
        assert srv.accion({"accion": "cambiar_modo", "modo": "real", "confirmar": "REAL"}) == "ok"
    finally:
        L.Broker = orig
    print("9) claves de Binance desde la app: Ed25519 generada en el servidor, prueba de conexión y cambio de modo")


def prueba_oci():
    """Asistente de Windows: firma de la API de Oracle y creación del servidor contra un Oracle falso."""
    import base64
    import io
    import json
    import urllib.error
    import oci_api as O
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    priv, pub, fp = O.generar_clave_api()
    assert fp == O.huella_de_privada(priv) and len(fp.split(":")) == 16 and "BEGIN PUBLIC KEY" in pub
    texto = ("[DEFAULT]\nuser=ocid1.user.oc1..aaa\nfingerprint=" + fp + "\ntenancy=ocid1.tenancy.oc1..bbb\n"
             "region=sa-saopaulo-1\nkey_file=<path to your private keyfile> # TODO\n")
    cfg = O.leer_configuracion(texto)
    assert cfg["region"] == "sa-saopaulo-1"
    try:
        O.leer_configuracion("hola"); assert False
    except ValueError:
        pass
    oci = O.OCI(cfg, priv)
    # la firma: texto firmado exacto, verificable con la pública
    h = oci.cabeceras("POST", "https://iaas.sa-saopaulo-1.oraclecloud.com/20160918/vcns?x=1", b'{"a":1}',
                      fecha="Thu, 05 Jan 2014 21:31:40 GMT")
    firmado = ("date: Thu, 05 Jan 2014 21:31:40 GMT\n(request-target): post /20160918/vcns?x=1\n"
               "host: iaas.sa-saopaulo-1.oraclecloud.com\ncontent-length: 7\ncontent-type: application/json\n"
               "x-content-sha256: " + h["x-content-sha256"])
    sig = h["authorization"].split('signature="')[1].rstrip('"')
    serialization.load_pem_public_key(pub.encode()).verify(base64.b64decode(sig), firmado.encode(), padding.PKCS1v15(),
                                                           hashes.SHA256())
    assert 'headers="date (request-target) host content-length content-type x-content-sha256"' in h["authorization"]
    assert f'keyId="ocid1.tenancy.oc1..bbb/ocid1.user.oc1..aaa/{fp}"' in h["authorization"]
    hg = oci.cabeceras("GET", "https://iaas.x/20160918/vcns", fecha="d")
    assert 'headers="date (request-target) host"' in hg["authorization"] and "x-content-sha256" not in hg
    # cloud-init y código
    cert, clave, huella = O.generar_certificado()
    tok = O.nuevo_token()
    sc = O.script_arranque(tok, cert, clave)
    assert sc.startswith("#!/bin/bash") and tok in sc and huella in sc and "instalar_servidor.sh" in sc
    assert C_leer(O.codigo_conexion("1.2.3.4", tok, huella)) == {"h": "1.2.3.4", "p": 8443, "t": tok, "f": huella}

    # Oracle falso: Ampere sin capacidad → usa la micro
    pedidos, estado = [], {"n": 0}

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def abrir(req):
        u, m = req.full_url, req.get_method()
        assert "authorization" in {k.lower() for k in req.headers}
        cuerpo = json.loads(req.data) if req.data else None
        pedidos.append((m, u.split("20160918")[1].split("?")[0], cuerpo))
        ruta = pedidos[-1][1]
        def r(x): return Resp(json.dumps(x).encode())
        if ruta == "/availabilityDomains": return r([{"name": "xx:SA-SAOPAULO-1-AD-1"}])
        if m == "GET" and ruta in ("/vcns", "/internetGateways", "/subnets"): return r([])
        if m == "POST" and ruta == "/vcns": return r({"id": "vcn1"})
        if ruta == "/vcns/vcn1": return r({"id": "vcn1", "lifecycleState": "AVAILABLE", "defaultRouteTableId": "rt1",
                                          "defaultSecurityListId": "sl1"})
        if m == "POST" and ruta == "/internetGateways": return r({"id": "igw1"})
        if ruta == "/internetGateways/igw1": return r({"id": "igw1", "lifecycleState": "AVAILABLE"})
        if m == "PUT": return r({})
        if m == "POST" and ruta == "/subnets": return r({"id": "sub1"})
        if ruta == "/subnets/sub1": return r({"id": "sub1", "lifecycleState": "AVAILABLE"})
        if ruta == "/images": return r([{"id": "img-" + u.split("shape=")[1].split("&")[0]}])
        if m == "POST" and ruta == "/instances":
            if cuerpo["shape"].startswith("VM.Standard.A1"):
                raise urllib.error.HTTPError(u, 500, "x", {}, io.BytesIO(
                    json.dumps({"code": "InternalError", "message": "Out of host capacity."}).encode()))
            return r({"id": "inst1"})
        if ruta == "/instances/inst1": return r({"id": "inst1", "lifecycleState": "RUNNING"})
        if ruta == "/vnicAttachments": return r([{"vnicId": "vnic1"}])
        if ruta == "/vnics/vnic1": return r({"publicIp": "9.9.9.9"})
        raise AssertionError(f"pedido inesperado {m} {ruta}")
    oci = O.OCI(cfg, priv, abrir=abrir)
    res = O.crear_servidor(oci, sc, "ssh-ed25519 AAAA bot-trading", log=lambda *a: None)
    assert res == {"ip": "9.9.9.9", "instancia": "inst1", "forma": "VM.Standard.E2.1.Micro"}, res
    lanz = [c for m, ru, c in pedidos if m == "POST" and ru == "/instances"]
    assert lanz[-1]["metadata"]["user_data"] == base64.b64encode(sc.encode()).decode()
    assert lanz[-1]["createVnicDetails"]["assignPublicIp"] is True
    reglas = next(c for m, ru, c in pedidos if m == "PUT" and ru == "/securityLists/sl1")["ingressSecurityRules"]
    assert {x["tcpOptions"]["destinationPortRange"]["min"] for x in reglas if x["protocol"] == "6"} == {8443}  # sin SSH
    # sin lugar en ninguna forma: reintenta solo hasta que aparece
    sin_lugar = {"veces": 2}
    abrir_orig = abrir

    def abrir2(req):
        if req.get_method() == "POST" and req.full_url.endswith("/instances") and sin_lugar["veces"] > 0:
            if json.loads(req.data)["shape"].startswith("VM.Standard.E2"):
                sin_lugar["veces"] -= 1
            raise urllib.error.HTTPError(req.full_url, 500, "x", {}, io.BytesIO(
                json.dumps({"code": "InternalError", "message": "Out of host capacity."}).encode()))
        return abrir_orig(req)
    msgs = []
    res = O.crear_servidor(O.OCI(cfg, priv, abrir=abrir2), sc, "k", log=msgs.append, espera=0)
    assert res["ip"] == "9.9.9.9" and sum("Reintento" in m for m in msgs) == 2, msgs
    try:
        O.crear_servidor(O.OCI(cfg, priv, abrir=lambda r: abrir2(r) if sin_lugar.update(veces=99) is None else None), sc,
                         "k", log=lambda *a: None, espera=0, reintentar_minutos=0)
        assert False, "sin lugar y sin tiempo: tiene que avisar"
    except O.ErrorOCI as e:
        assert e.sin_capacidad()
    try:
        O.crear_servidor(O.OCI(dict(cfg, region="us-ashburn-1"), priv, abrir=abrir), sc, "k", log=lambda *a: None)
        assert False
    except ValueError:
        pass
    # asistente de Android: firma hecha afuera (Java en el celular), script sin certificado y el servidor crea el suyo
    import argparse
    import hashlib
    import socket
    import ssl
    import threading
    sys.path.append(os.path.join(RAIZ, "android"))
    import cripto_android as KA
    pa, _pub, fpa = KA.generar_clave_api()
    cfga = dict(cfg, fingerprint=fpa)
    O.OCI(cfga, firmar=KA.firmador(pa), abrir=abrir).get("/vcns", compartmentId="x")
    sa = O.script_arranque("TOKEN-ANDROID")
    assert "TOKEN-ANDROID" in sa and "servidor.crt" not in sa and "huella" not in sa
    import servidor as SV
    d = carpeta_nueva()
    SV.guardar_config({"token": "TOKEN-ANDROID", "puerto": 8443})
    SV.cmd_preparar(argparse.Namespace(ip="127.0.0.1", nuevo=False, puerto=8443))
    c = SV.leer_config()
    assert c["token"] == "TOKEN-ANDROID" and c["ip"] == "127.0.0.1" and os.path.exists(os.path.join(d, "servidor.crt"))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain("servidor.crt", "servidor.key")
    ls = socket.socket(); ls.bind(("127.0.0.1", 0)); ls.listen(1)

    def atender():
        con, _ = ls.accept()
        try:
            ctx.wrap_socket(con, server_side=True).close()
        except OSError:
            pass
    threading.Thread(target=atender, daemon=True).start()
    assert O.huella_servidor("127.0.0.1", ls.getsockname()[1]) == c["huella"]
    ls.close()
    print("10) asistente de Oracle: firma de la API, script de arranque y creación del servidor (con Ampere sin lugar; "
          "también el de Android, con certificado creado por el servidor)")


def C_leer(cod):
    import cliente_api
    return cliente_api.leer_codigo(cod)


def prueba_actualizador():
    import actualizador as AC
    import config as K
    d = carpeta_nueva()
    app = os.path.join(d, "app"); os.makedirs(app)
    for f, txt in {"app.py": "viejo", "config.py": "viejo", "requirements.txt": "", "ajustes.json": '{"modo":"demo"}',
                   "estado_demo.json": "{}", "claves_demo.dat": "x"}.items():
        open(os.path.join(app, f), "w").write(txt)
    zp = os.path.join(d, "actualizacion.zip")
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("app.py", "nuevo"); z.writestr("config.py", "nuevo"); z.writestr("requirements.txt", "")
        z.writestr("auto.py", "nuevo"); z.writestr("ajustes.json", "{}")  # este no debe pisarse
        z.writestr("estrategias/NUEVA.json", "{}"); z.writestr("mis_estrategias/X.json", "{}")  # catálogo sí, propias no
    info = dict(version="99.0", url="file://" + zp.replace("\\", "/"), tamano=os.path.getsize(zp))
    hechos = AC.instalar(info, carpeta=app)
    leer = lambda f: open(os.path.join(app, f)).read()
    assert leer("app.py") == "nuevo" and leer("auto.py") == "nuevo" and leer("estrategias/NUEVA.json") == "{}"
    assert not os.path.exists(os.path.join(app, "mis_estrategias"))
    assert leer("ajustes.json") == '{"modo":"demo"}' and leer("claves_demo.dat") == "x"
    assert open(os.path.join(app, "respaldos", K.VERSION, "app.py")).read() == "viejo"
    assert AC.version_tupla("v1.10") > AC.version_tupla("1.9") > AC.version_tupla("1.4.1") > AC.version_tupla("1.4")
    print(f"4) actualizador: {len(hechos)} archivos reemplazados, datos del usuario intactos, respaldo guardado")


if __name__ == "__main__":
    t0 = time.time()
    prueba_backtest()
    prueba_auto()
    prueba_binance(4)
    prueba_binance(11, auto=True)
    prueba_actualizador()
    prueba_reglas()
    prueba_laboratorio()
    prueba_reparto()
    prueba_claves_desde_app()
    prueba_oci()
    print(f"TODO OK en {time.time() - t0:.0f} s")
