# BLUE FISH PRIME Master App
Premium dark-glass trading app: login/register, Free/Premium in DB, cataloger
(MHI, Three Musketeers, colour-sequence, MSC-C confluence), AI live signal,
checker/backtest MTG1, live chart. Data stays server-side: app calls this
server, server calls bluefishprime.my with DATA_API_KEY (never in APK).

## Run / Coolify
New Coolify app from this folder (Dockerfile), domain e.g. app.bluefishprime.my,
persistent volume /data, env: APP_SECRET, ADMIN_PASSWORD, DATA_API_KEY (private license key, REQUIRED — no demo fallback; without it API returns 503 live_data_not_configured), DATA_API_BASE=https://bluefishprime.my.
Grant premium: POST /api/admin/grant {username,days} header X-Admin-Password.

## APK
This is an installable PWA (Add to Home Screen) and Capacitor/TWA-ready
(capacitor.config.json, appId my.bluefishprime.app). Building a signed .apk
needs Android SDK / a build machine - not present on this VM, so no .apk
binary is included yet. Server URL in config = your domain, so APK updates
without reinstall when server updates.
