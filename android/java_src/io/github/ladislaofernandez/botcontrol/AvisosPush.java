package io.github.ladislaofernandez.botcontrol;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

import com.google.firebase.messaging.FirebaseMessagingService;
import com.google.firebase.messaging.RemoteMessage;

import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.zip.CRC32;

/**
 * Recibe los avisos del servidor (como datos) y arma la notificación con el texto completo: se ve en una línea y se
 * expande deslizándola hacia abajo, aunque la app esté cerrada. El número de la notificación sale de la etiqueta del
 * aviso igual que en notificaciones.py, así el mismo aviso nunca aparece dos veces.
 */
public class AvisosPush extends FirebaseMessagingService {
    static final String CANAL = "operaciones";

    @Override
    public void onMessageReceived(RemoteMessage m) {
        Map<String, String> d = m.getData();
        String titulo = d.get("titulo");
        String cuerpo = d.get("cuerpo");
        if (titulo == null && m.getNotification() != null) {
            titulo = m.getNotification().getTitle();
            cuerpo = m.getNotification().getBody();
        }
        if (titulo == null) {
            return;
        }
        if (cuerpo == null) {
            cuerpo = "";
        }
        String etiqueta = d.get("etiqueta");
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            if (nm.getNotificationChannel(CANAL) == null) {
                NotificationChannel ch = new NotificationChannel(CANAL, "Operaciones del bot",
                        NotificationManager.IMPORTANCE_HIGH);
                ch.setDescription("Cuando el bot abre o cierra una operación");
                nm.createNotificationChannel(ch);
            }
            b = new Notification.Builder(this, CANAL);
        } else {
            b = new Notification.Builder(this);
            b.setPriority(Notification.PRIORITY_HIGH);
            b.setDefaults(Notification.DEFAULT_ALL);
        }
        b.setSmallIcon(getApplicationInfo().icon);
        b.setContentTitle(titulo);
        b.setContentText(cuerpo);
        b.setStyle(new Notification.BigTextStyle().bigText(cuerpo));
        b.setAutoCancel(true);
        b.setOnlyAlertOnce(true);
        Intent abrir = getPackageManager().getLaunchIntentForPackage(getPackageName());
        if (abrir != null) {
            b.setContentIntent(PendingIntent.getActivity(this, 0, abrir,
                    PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        }
        String clave = etiqueta != null ? etiqueta : (titulo + "|" + cuerpo);
        if (clave.length() > 60) {
            clave = clave.substring(0, 60);
        }
        CRC32 crc = new CRC32();
        crc.update(clave.getBytes(StandardCharsets.UTF_8));
        nm.notify((int) (crc.getValue() & 0x7FFFFFFFL), b.build());
    }
}
