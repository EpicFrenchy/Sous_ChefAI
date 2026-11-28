# Testing the voice UI from a phone or tablet (HTTPS)

Browsers only allow `getUserMedia` (the microphone) in a **secure context**: `https://` or
`http://localhost`. On your laptop, `make voice-dev` and http://localhost:8000/debug.html work as is.
A phone opening `http://192.168.x.x:8000` is *not* a secure context, so the mic is blocked and the
page shows the `insecure_context` error.

## Option A: local certificate with mkcert (same Wi-Fi)
1. Install [mkcert](https://github.com/FiloSottile/mkcert), then run `mkcert -install`.
2. Run `mkcert 192.168.1.23 localhost` (use your laptop's LAN IP). This creates `192.168.1.23+1.pem` and `192.168.1.23+1-key.pem`.
3. Serve over HTTPS:
   ```bash
   cd backend && uv run uvicorn app.api.main:app --host 0.0.0.0 --port 8443 --ssl-certfile ../192.168.1.23+1.pem --ssl-keyfile ../192.168.1.23+1-key.pem
   ```
4. On the phone, install mkcert's root CA (`mkcert -CAROOT` shows its location). iOS: AirDrop `rootCA.pem`, install the profile, then enable it under Settings → General → About → Certificate Trust Settings. Android: Settings → Security → Install certificate.
5. Open `https://192.168.1.23:8443/debug.html`.

## Option B: a tunnel (quickest, needs internet)
Use `cloudflared tunnel --url http://localhost:8000` or `ngrok http 8000`, then open the printed `https://…` URL on
the phone. The tunnel provider can see the traffic, so prefer option A for real cooking sessions.

Phone tips: keep the screen awake while cooking, and test the echo self-test on the phone's own speaker.
Phones vary most in echo cancellation quality.
