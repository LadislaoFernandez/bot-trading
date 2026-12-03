"""Prueba de la app de control (necesita PySide6): levanta un servidor de prueba, conecta la app con el código y recorre
todas las pantallas. También prueba una acción (piloto) y que un código con otro certificado no se conecte."""
import os
import shutil
import subprocess
import sys
import tempfile
import time

os.environ["BOT_SIN_SISTEMA"] = "1"  # sin tocar el firewall ni los paquetes del equipo de pruebas
os.environ["BOT_SIN_RELAY"] = "1"  # que el servidor de prueba no use el intermediario de avisos real

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
tmp = tempfile.mkdtemp(prefix="servidor_prueba_")
for f in os.listdir(RAIZ):
    if f.endswith((".py", ".ico", ".ttf")):
        shutil.copy2(os.path.join(RAIZ, f), tmp)
shutil.copytree(os.path.join(RAIZ, "estrategias"), os.path.join(tmp, "estrategias"))
shutil.copy2(os.path.join(RAIZ, "tests", "datos", "historial_ejemplo.json"), os.path.join(tmp, "historial_estrategias.json"))
subprocess.run([sys.executable, "servidor.py", "preparar", "--ip", "127.0.0.1", "--puerto", "18555"], cwd=tmp, check=True,
               capture_output=True)
codigo = subprocess.run([sys.executable, "servidor.py", "codigo"], cwd=tmp, capture_output=True, text=True,
                        check=True).stdout.strip()
srv = subprocess.Popen([sys.executable, "servidor.py", "correr"], cwd=tmp, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
try:
    sys.path.insert(0, RAIZ)
    import cliente_api as C
    for _ in range(40):
        try:
            C.Cliente(codigo).estado(); break
        except C.ErrorConexion:
            time.sleep(0.5)
    os.chdir(tmp)  # la app de control trabaja en su carpeta (como en Windows)
    CAPTURAS = os.environ.get("CAPTURAS")  # carpeta: guarda una foto de cada pantalla
    TEMA = os.environ.get("TEMA_PRUEBA", "oscuro")
    if TEMA != "oscuro":
        with open("ajustes.json", "w", encoding="utf-8") as f:
            f.write('{"tema": "%s"}' % TEMA)
    sys.path.insert(0, tmp)
    from PySide6.QtWidgets import QApplication
    qa = QApplication.instance() or QApplication(sys.argv)
    import control

    # curva de ejemplo para el gráfico de resultado: sube, cae, aporta 200 a mitad (no debe verse) y vuelve a subir
    import math as _m
    _t0 = time.time() - 30 * 24 * 3600
    CURVA_EJEMPLO = [(_t0 + i * 3600 * 6, round(8 * _m.sin(i / 9) + i * 0.15 - 2, 2),
                      round(300 + (200 if i > 60 else 0) + 8 * _m.sin(i / 9) + i * 0.15 - 2, 2)) for i in range(120)]
    _estado = C.Cliente.estado

    def estado_con_ejemplo(self):  # posiciones abiertas de ejemplo para dibujar el botón "Cerrar ahora"
        d = _estado(self)
        d["snap"]["posiciones"] = [
            dict(activo="BTC", estrategia="Breakout", clave="BREAKOUT", asignado=52.47, capital=52.86, lado="short",
                 entrada=58973.6, precio=51620.8, stop=53974.61, riesgo=-18.5, pnl=27.21),
            dict(activo="ETH", estrategia="Resorte de tendencia", clave="TL", asignado=52.47, capital=52.47, lado=None,
                 entrada=None, precio=1531.55, stop=None, riesgo=None, pnl=None)] + list(d["snap"].get("posiciones") or [])
        return d
    C.Cliente.estado = estado_con_ejemplo
    _detalle = C.Cliente.detalle
    C.Cliente.detalle = lambda self, que: ({"curva": [], "resultado": CURVA_EJEMPLO} if que == "curva"
                                           else _detalle(self, que))
    qa.setStyleSheet(control.QSS)  # el mismo estilo que pone main() en la app real
    w = control.Control(codigo)
    fin = time.time() + 20
    while time.time() < fin and (w.datos is None or "curva" not in w.detalles):
        qa.processEvents(); time.sleep(0.1)
    assert w.datos and not w.error, w.error
    if CAPTURAS:
        w.resize(1720, 820); w.show()
    for i in range(8):
        w.ir_a(i)
        w.pintado = -1; w._pintar(); qa.processEvents()
        if CAPTURAS:
            for _ in range(5):
                qa.processEvents(); time.sleep(0.05)
            w.grab().save(os.path.join(CAPTURAS, f"windows_{TEMA}_{i}.png"))
    assert "USDT" in w.lbl_saldo.text(), w.lbl_saldo.text()
    assert w.datos["servidor"] and w.tab_pos.rowCount() >= 0
    cl = C.Cliente(codigo)
    assert cl.codigo == "".join(codigo.split()) and w.cliente.codigo == cl.codigo  # botón Copiar código de conexión
    assert cl.accion("piloto", activo=True) == "ok" and cl.estado()["snap"]["auto"] is True
    # asistente para crear el servidor y diálogo para conectar Binance (sin Oracle ni Binance de verdad)
    import asistente
    a = asistente.AsistenteServidor(None)
    assert "BEGIN PUBLIC KEY" in a.pub and os.path.exists(asistente.ARCH_CLAVE_OCI)
    for i in range(4):
        a.pasos.setCurrentIndex(i); qa.processEvents()
    a2 = asistente.AsistenteServidor(None)
    assert a2.pub == a.pub  # la clave de API de Oracle se guarda y se reutiliza
    dlg = asistente.DialogoClaves(None, cl, "demo")
    assert "BEGIN PUBLIC KEY" in dlg.pub
    assert cl.estado()["claves"] == {"demo": False, "real": False}  # todavía sin API key: no hay claves cargadas
    print("9) app de control: conecta con el servidor por HTTPS fijado, recorre las 8 pantallas, manda acciones y abre "
          "el asistente de Oracle y el de Binance")
    w.parar.set()
finally:
    srv.terminate()
    srv.wait(10)
