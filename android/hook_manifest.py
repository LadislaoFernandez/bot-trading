"""Gancho de python-for-android: antes de compilar con gradle, agrega al manifiesto el servicio que recibe los avisos
de Firebase (AvisosPush.java), que buildozer no deja declarar con su filtro de mensajes."""
import os

SERVICIO = ('<service android:name="io.github.ladislaofernandez.botcontrol.AvisosPush" android:exported="false">'
            '<intent-filter><action android:name="com.google.firebase.MESSAGING_EVENT" /></intent-filter></service>')


def before_apk_assemble(toolchain):
    for p in ("src/main/AndroidManifest.xml", "AndroidManifest.xml"):
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            s = f.read()
        if "AvisosPush" not in s:
            s = s.replace("</application>", SERVICIO + "\n    </application>", 1)
            with open(p, "w", encoding="utf-8") as f:
                f.write(s)
            print("manifiesto: servicio de avisos agregado en", p)
