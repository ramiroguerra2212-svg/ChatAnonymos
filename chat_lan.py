import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
AUDIO_FILE = BASE_DIR / "notif.mp3"
PUERTO_DEFAULT = int(os.environ.get("PORT", "8080"))
AUTODESBLOQUEO_SEGUNDOS = 60

SALAS_META = [
    {"id": "general", "nombre": "Sala Principal", "color": "#0f172a", "lockable": False},
    {"id": "rojo", "nombre": "Rojo", "color": "#dc2626", "lockable": True},
    {"id": "azul", "nombre": "Azul", "color": "#2563eb", "lockable": True},
    {"id": "verde", "nombre": "Verde", "color": "#16a34a", "lockable": True},
    {"id": "morado", "nombre": "Morado", "color": "#9333ea", "lockable": True},
    {"id": "ambar", "nombre": "Ámbar", "color": "#d97706", "lockable": True},
]

SALAS_MAP = {s["id"]: s for s in SALAS_META}

LOCK = threading.Lock()
MENSAJES = {s["id"]: [] for s in SALAS_META}
CLIENTES_SSE = []  # lista de dicts: {"queue": [], "lock": Lock, "session_id": str}
SESIONES_ACTIVAS = {}  # session_id -> {"sala": str, "last_seen": float}

# Estado de bloqueo por sala (solo salas lockable)
# room_id -> {"locked": bool, "pin_hash": str, "owner_token": str, "empty_since": float | None}
ESTADOS_SALA = {
    s["id"]: {"locked": False, "pin_hash": "", "owner_token": "", "empty_since": None}
    for s in SALAS_META
}


def hash_pin(pin: str) -> str:
    return hashlib.sha256(pin.encode("utf-8")).hexdigest()


def make_owner_token() -> str:
    return hmac.new(os.urandom(16), str(time.time()).encode("utf-8"), hashlib.sha256).hexdigest()


def snapshot_rooms():
    now = time.time()
    out = []
    for meta in SALAS_META:
        rid = meta["id"]
        st = ESTADOS_SALA[rid]
        active_count = sum(
            1 for s in SESIONES_ACTIVAS.values()
            if s["sala"] == rid and (now - s["last_seen"]) <= 20
        )
        out.append({
            "id": rid,
            "nombre": meta["nombre"],
            "color": meta["color"],
            "lockable": meta["lockable"],
            "locked": bool(meta["lockable"] and st["locked"]),
            "usuarios": active_count,
        })
    return out


def broadcast_event(event_name: str, payload: dict):
    data = json.dumps(payload, ensure_ascii=False)
    frame = f"event: {event_name}\ndata: {data}\n\n".encode("utf-8")
    with LOCK:
        for client in list(CLIENTES_SSE):
            with client["lock"]:
                client["queue"].append(frame)


def verificar_inactividad_loop():
    while True:
        time.sleep(5)
        now = time.time()
        eventos = []
        with LOCK:
            # Limpiar sesiones inactivas
            stale = [sid for sid, info in SESIONES_ACTIVAS.items() if (now - info["last_seen"]) > 25]
            for sid in stale:
                del SESIONES_ACTIVAS[sid]

            for meta in SALAS_META:
                rid = meta["id"]
                if not meta["lockable"]:
                    continue
                st = ESTADOS_SALA[rid]
                if not st["locked"]:
                    st["empty_since"] = None
                    continue

                occupants = [
                    sid for sid, info in SESIONES_ACTIVAS.items()
                    if info["sala"] == rid and (now - info["last_seen"]) <= 20
                ]
                if len(occupants) == 0:
                    if st["empty_since"] is None:
                        st["empty_since"] = now
                    elif (now - st["empty_since"]) >= AUTODESBLOQUEO_SEGUNDOS:
                        st["locked"] = False
                        st["pin_hash"] = ""
                        st["owner_token"] = ""
                        st["empty_since"] = None
                        eventos.append((
                            "toast",
                            {
                                "room": rid,
                                "message": f"La sala {meta['nombre']} se desbloqueó automáticamente tras 1 minuto sin usuarios y ahora es pública.",
                            },
                        ))
                        eventos.append(("rooms", {"rooms": snapshot_rooms()}))
                else:
                    st["empty_since"] = None

        for ev_name, payload in eventos:
            broadcast_event(ev_name, payload)


HTML_PAGE = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ChatAnonymos — Salas</title>
<style>
  * { box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
  body { margin: 0; background: #0b1220; color: #e2e8f0; display: flex; flex-direction: column; height: 100dvh; }
  header { display: flex; align-items: center; justify-content: space-between; padding: 12px 16px; background: #111827; border-bottom: 1px solid #1f2937; gap: 8px; flex-wrap: wrap; }
  .brand { font-weight: 700; font-size: 16px; }
  .controls { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  input, button { border-radius: 8px; border: 1px solid #334155; padding: 8px 10px; font-size: 14px; }
  input { background: #0f172a; color: #f8fafc; }
  button { background: #2563eb; color: #fff; cursor: pointer; font-weight: 600; border: none; }
  button.secondary { background: #334155; }
  button.danger { background: #dc2626; }
  button:disabled { opacity: .5; cursor: not-allowed; }

  .rooms { display: flex; gap: 8px; padding: 10px 14px; background: #0f172a; overflow-x: auto; border-bottom: 1px solid #1e293b; }
  .room-btn { display: inline-flex; align-items: center; gap: 7px; padding: 8px 12px; border-radius: 999px; background: #1e293b; color: #e2e8f0; white-space: nowrap; border: 2px solid transparent; }
  .room-btn.active { border-color: #f8fafc; }
  .dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
  .lock-pill { font-size: 12px; padding: 2px 7px; border-radius: 999px; font-weight: 700; }
  .lock-red { background: rgba(220,38,38,.22); color: #fca5a5; border: 1px solid #ef4444; box-shadow: 0 0 10px rgba(239,68,68,.55); }
  .lock-green { background: rgba(22,163,74,.2); color: #86efac; border: 1px solid #22c55e; }

  .room-bar { display: flex; justify-content: space-between; align-items: center; padding: 10px 16px; background: #111827; border-bottom: 1px solid #1f2937; gap: 10px; flex-wrap: wrap; }
  .status-badge { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; }

  #messages { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 10px; }
  .msg { background: #1e293b; padding: 10px 12px; border-radius: 10px; max-width: 82%; }
  .msg-meta { font-size: 12px; color: #94a3b8; margin-bottom: 4px; }

  .composer { display: flex; gap: 8px; padding: 12px; background: #111827; border-top: 1px solid #1f2937; }
  .composer input { flex: 1; }

  .toast { position: fixed; top: 18px; right: 18px; background: #0f172a; color: #f8fafc; border: 1px solid #22c55e; border-left: 5px solid #22c55e; padding: 12px 16px; border-radius: 10px; box-shadow: 0 10px 25px rgba(0,0,0,.45); z-index: 9999; max-width: 340px; opacity: 1; transition: opacity .9s ease, transform .9s ease; }
  .toast.fade-out { opacity: 0; transform: translateY(-8px); pointer-events: none; }

  .modal-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,.65); display: none; align-items: center; justify-content: center; z-index: 9000; padding: 16px; }
  .modal-backdrop.show { display: flex; }
  .modal { background: #111827; border: 1px solid #334155; border-radius: 12px; padding: 18px; width: 100%; max-width: 360px; display: flex; flex-direction: column; gap: 10px; }
</style>
</head>
<body>
  <header>
    <div class="brand">ChatAnonymos</div>
    <div class="controls">
      <input id="nick" placeholder="Tu apodo" value="Anónimo" maxlength="24" style="width:130px;">
      <button class="secondary" id="btnSound" type="button">Sonido: ON</button>
    </div>
  </header>

  <nav class="rooms" id="roomsBar"></nav>

  <div class="room-bar">
    <div class="status-badge" id="roomStatus">Cargando...</div>
    <div class="controls" id="roomActions"></div>
  </div>

  <div id="messages"></div>

  <form class="composer" id="sendForm">
    <input id="msgInput" placeholder="Escribe un mensaje..." autocomplete="off" required>
    <button type="submit">Enviar</button>
  </form>

  <div class="modal-backdrop" id="modalBackdrop">
    <div class="modal">
      <h3 id="modalTitle" style="margin:0;">Clave de sala</h3>
      <p id="modalDesc" style="margin:0;font-size:13px;color:#94a3b8;"></p>
      <input id="modalPin" type="password" placeholder="Ingresa la clave" autocomplete="off">
      <div style="display:flex;gap:8px;justify-content:flex-end;">
        <button type="button" class="secondary" id="modalCancel">Cancelar</button>
        <button type="button" id="modalConfirm">Confirmar</button>
      </div>
    </div>
  </div>

<script>
const state = {
  currentRoom: "general",
  rooms: [],
  soundOn: true,
  ownerTokens: JSON.parse(localStorage.getItem("ca_owner_tokens") || "{}"),
  modalMode: null, // "lock" | "unlock"
  modalRoom: null,
};

const audio = new Audio("/notif.mp3");

function saveOwners() {
  localStorage.setItem("ca_owner_tokens", JSON.stringify(state.ownerTokens));
}

function showToast(text) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = text;
  document.body.appendChild(el);
  setTimeout(() => el.classList.add("fade-out"), 2400);
  setTimeout(() => el.remove(), 3400);
}

function playNotif() {
  if (!state.soundOn) return;
  audio.currentTime = 0;
  audio.play().catch(() => {});
}

function getRoomMeta(id) {
  return state.rooms.find(r => r.id === id) || { id, nombre: id, color: "#334155", lockable: false, locked: false, usuarios: 0 };
}

function renderRooms() {
  const bar = document.getElementById("roomsBar");
  bar.innerHTML = "";
  for (const r of state.rooms) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "room-btn" + (r.id === state.currentRoom ? " active" : "");

    const dot = document.createElement("span");
    dot.className = "dot";
    dot.style.background = r.color;

    const name = document.createElement("span");
    name.textContent = r.nombre;

    btn.append(dot, name);

    if (r.lockable) {
      const pill = document.createElement("span");
      pill.className = "lock-pill " + (r.locked ? "lock-red" : "lock-green");
      pill.textContent = r.locked ? "🔒 Bloqueada" : "🔓 Libre";
      btn.appendChild(pill);
    }

    btn.onclick = () => enterRoom(r.id);
    bar.appendChild(btn);
  }
  renderRoomBar();
}

function renderRoomBar() {
  const r = getRoomMeta(state.currentRoom);
  const statusEl = document.getElementById("roomStatus");
  const actionsEl = document.getElementById("roomActions");
  actionsEl.innerHTML = "";

  if (!r.lockable) {
    statusEl.innerHTML = `<span class="dot" style="background:${r.color}"></span> ${r.nombre} · Siempre pública (no bloqueable) · ${r.usuarios} en sala`;
    return;
  }

  const badge = r.locked
    ? `<span class="lock-pill lock-red">🔒 Candado rojo encendido: Privada</span>`
    : `<span class="lock-pill lock-green">🔓 Candado verde abierto: Pública</span>`;
  statusEl.innerHTML = `<span class="dot" style="background:${r.color}"></span> ${r.nombre} · ${badge} · ${r.usuarios} en sala`;

  const isOwner = Boolean(r.locked && state.ownerTokens[r.id]);

  if (!r.locked) {
    const lockBtn = document.createElement("button");
    lockBtn.type = "button";
    lockBtn.textContent = "Bloquear con clave";
    lockBtn.onclick = () => openModal("lock", r.id);
    actionsEl.appendChild(lockBtn);
  } else if (isOwner) {
    const logoutBtn = document.createElement("button");
    logoutBtn.type = "button";
    logoutBtn.className = "danger";
    logoutBtn.textContent = "Cerrar sesión (hacer pública)";
    logoutBtn.onclick = () => logoutRoom(r.id);
    actionsEl.appendChild(logoutBtn);
  }
}

function openModal(mode, roomId) {
  const r = getRoomMeta(roomId);
  state.modalMode = mode;
  state.modalRoom = roomId;
  document.getElementById("modalTitle").textContent =
    mode === "lock" ? `Bloquear ${r.nombre}` : `Entrar a ${r.nombre}`;
  document.getElementById("modalDesc").textContent =
    mode === "lock"
      ? "Solo quien tenga esta clave podrá ingresar. Solo tú verás el botón de cerrar sesión."
      : "Esta sala está bloqueada con clave. Ingrésala para acceder.";
  const pinInput = document.getElementById("modalPin");
  pinInput.value = "";
  document.getElementById("modalBackdrop").classList.add("show");
  pinInput.focus();
}

function closeModal() {
  document.getElementById("modalBackdrop").classList.remove("show");
  state.modalMode = null;
  state.modalRoom = null;
}

document.getElementById("modalCancel").onclick = closeModal;

document.getElementById("modalConfirm").onclick = async () => {
  const pin = document.getElementById("modalPin").value.trim();
  if (!pin) return;
  const roomId = state.modalRoom;
  const mode = state.modalMode;

  if (mode === "lock") {
    const res = await fetch("/api/room/lock", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ room: roomId, pin }),
    });
    const data = await res.json();
    if (!res.ok) {
      showToast(data.error || "No se pudo bloquear la sala.");
      return;
    }
    state.ownerTokens[roomId] = data.owner_token;
    saveOwners();
    closeModal();
    await enterRoom(roomId, pin);
    showToast(`Sala ${getRoomMeta(roomId).nombre} bloqueada con clave.`);
  } else if (mode === "unlock") {
    await enterRoom(roomId, pin);
    closeModal();
  }
};

async function logoutRoom(roomId) {
  const ownerToken = state.ownerTokens[roomId] || "";
  const res = await fetch("/api/room/logout", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room: roomId, owner_token: ownerToken }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.error || "No se pudo cerrar sesión.");
    return;
  }
  delete state.ownerTokens[roomId];
  saveOwners();
  renderRoomBar();
}

async function enterRoom(roomId, pin = "") {
  const res = await fetch("/api/room/enter", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room: roomId, pin }),
  });
  const data = await res.json();
  if (res.status === 403 && data.needs_pin) {
    openModal("unlock", roomId);
    return;
  }
  if (!res.ok) {
    showToast(data.error || "Clave incorrecta.");
    return;
  }
  state.currentRoom = roomId;
  renderRooms();
  renderMessages(data.messages || []);
}

function renderMessages(list) {
  const box = document.getElementById("messages");
  box.innerHTML = "";
  for (const m of list) {
    appendMessageNode(m);
  }
  box.scrollTop = box.scrollHeight;
}

function appendMessageNode(m) {
  const box = document.getElementById("messages");
  const div = document.createElement("div");
  div.className = "msg";
  div.innerHTML = `<div class="msg-meta">${escapeHtml(m.nick)} · ${escapeHtml(m.hora)}</div><div>${escapeHtml(m.text)}</div>`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}

document.getElementById("sendForm").onsubmit = async (e) => {
  e.preventDefault();
  const input = document.getElementById("msgInput");
  const text = input.value.trim();
  if (!text) return;
  const nick = document.getElementById("nick").value.trim() || "Anónimo";
  const res = await fetch("/api/send", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room: state.currentRoom, nick, text }),
  });
  if (res.ok) {
    input.value = "";
  } else {
    const data = await res.json().catch(() => ({}));
    showToast(data.error || "No se pudo enviar el mensaje.");
  }
};

document.getElementById("btnSound").onclick = () => {
  state.soundOn = !state.soundOn;
  document.getElementById("btnSound").textContent = "Sonido: " + (state.soundOn ? "ON" : "OFF");
};

function connectSSE() {
  const es = new EventSource("/events");
  es.addEventListener("rooms", (e) => {
    const data = JSON.parse(e.data);
    state.rooms = data.rooms || [];
    renderRooms();
  });
  es.addEventListener("message", (e) => {
    const m = JSON.parse(e.data);
    if (m.room === state.currentRoom) {
      appendMessageNode(m);
      playNotif();
    }
  });
  es.addEventListener("toast", (e) => {
    const data = JSON.parse(e.data);
    if (data.room && state.ownerTokens[data.room] && data.message.includes("automáticamente")) {
      delete state.ownerTokens[data.room];
      saveOwners();
      renderRoomBar();
    }
    showToast(data.message);
  });
  es.onerror = () => {
    es.close();
    setTimeout(connectSSE, 2000);
  };
}

async function init() {
  await enterRoom("general");
  connectSSE();
}
init();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _get_session_id(self):
        raw = self.headers.get("Cookie", "")
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            pass
        morsel = jar.get("ca_sid")
        if morsel and morsel.value:
            return morsel.value
        return uuid.uuid4().hex

    def _get_room_grants(self):
        raw = self.headers.get("Cookie", "")
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            pass
        morsel = jar.get("ca_grants")
        if not morsel:
            return {}
        try:
            data = json.loads(morsel.value)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _send_json(self, status: int, payload: dict, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        path = urlparse(self.path).path
        sid = self._get_session_id()
        now = time.time()

        with LOCK:
            if sid not in SESIONES_ACTIVAS:
                SESIONES_ACTIVAS[sid] = {"sala": "general", "last_seen": now}
            else:
                SESIONES_ACTIVAS[sid]["last_seen"] = now

        if path == "/":
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Set-Cookie", f"ca_sid={sid}; Path=/; SameSite=Lax")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/notif.mp3" and AUDIO_FILE.exists():
            body = AUDIO_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/events":
            client = {"queue": [], "lock": threading.Lock(), "session_id": sid}
            with LOCK:
                CLIENTES_SSE.append(client)
                initial_rooms = json.dumps({"rooms": snapshot_rooms()}, ensure_ascii=False)

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            try:
                self.wfile.write(f"event: rooms\ndata: {initial_rooms}\n\n".encode("utf-8"))
                self.wfile.flush()
                last_ping = time.time()
                while True:
                    chunks = []
                    with client["lock"]:
                        if client["queue"]:
                            chunks = client["queue"][:]
                            client["queue"].clear()
                    if chunks:
                        for ch in chunks:
                            self.wfile.write(ch)
                        self.wfile.flush()
                    elif time.time() - last_ping >= 15:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = time.time()

                    with LOCK:
                        if sid in SESIONES_ACTIVAS:
                            SESIONES_ACTIVAS[sid]["last_seen"] = time.time()
                    time.sleep(0.5)
            except Exception:
                pass
            finally:
                with LOCK:
                    if client in CLIENTES_SSE:
                        CLIENTES_SSE.remove(client)
            return

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        path = urlparse(self.path).path
        sid = self._get_session_id()
        grants = self._get_room_grants()
        now = time.time()

        try:
            data = self._read_json()
        except Exception:
            self._send_json(400, {"error": "JSON inválido"})
            return

        if path == "/api/room/lock":
            room = str(data.get("room", "")).strip()
            pin = str(data.get("pin", "")).strip()
            meta = SALAS_MAP.get(room)
            if not meta:
                self._send_json(404, {"error": "Sala no encontrada"})
                return
            if not meta["lockable"]:
                self._send_json(400, {"error": "La sala principal no se puede bloquear"})
                return
            if len(pin) < 1:
                self._send_json(400, {"error": "Debes ingresar una clave"})
                return

            with LOCK:
                st = ESTADOS_SALA[room]
                if st["locked"]:
                    self._send_json(409, {"error": "La sala ya está bloqueada"})
                    return
                owner_token = make_owner_token()
                pin_h = hash_pin(pin)
                st["locked"] = True
                st["pin_hash"] = pin_h
                st["owner_token"] = owner_token
                st["empty_since"] = None
                grants[room] = pin_h
                rooms_snap = snapshot_rooms()

            broadcast_event("rooms", {"rooms": rooms_snap})
            cookie_hdr = f"ca_grants={json.dumps(grants)}; Path=/; SameSite=Lax"
            self._send_json(200, {"ok": True, "owner_token": owner_token}, [("Set-Cookie", cookie_hdr)])
            return

        if path == "/api/room/enter":
            room = str(data.get("room", "general")).strip()
            pin = str(data.get("pin", "")).strip()
            meta = SALAS_MAP.get(room)
            if not meta:
                self._send_json(404, {"error": "Sala no encontrada"})
                return

            cookie_hdr = None
            with LOCK:
                st = ESTADOS_SALA[room]
                if meta["lockable"] and st["locked"]:
                    granted_hash = grants.get(room, "")
                    pin_ok = bool(pin and hmac.compare_digest(hash_pin(pin), st["pin_hash"]))
                    grant_ok = bool(granted_hash and hmac.compare_digest(granted_hash, st["pin_hash"]))
                    if not (pin_ok or grant_ok):
                        self._send_json(403, {"error": "Clave incorrecta", "needs_pin": True})
                        return
                    if pin_ok:
                        grants[room] = st["pin_hash"]
                        cookie_hdr = f"ca_grants={json.dumps(grants)}; Path=/; SameSite=Lax"

                SESIONES_ACTIVAS[sid] = {"sala": room, "last_seen": now}
                msgs = list(MENSAJES[room])
                rooms_snap = snapshot_rooms()

            broadcast_event("rooms", {"rooms": rooms_snap})
            headers = [("Set-Cookie", cookie_hdr)] if cookie_hdr else None
            self._send_json(200, {"ok": True, "room": room, "messages": msgs}, headers)
            return

        if path == "/api/room/logout":
            room = str(data.get("room", "")).strip()
            owner_token = str(data.get("owner_token", "")).strip()
            meta = SALAS_MAP.get(room)
            if not meta or not meta["lockable"]:
                self._send_json(400, {"error": "Sala inválida"})
                return

            with LOCK:
                st = ESTADOS_SALA[room]
                if not st["locked"]:
                    self._send_json(400, {"error": "La sala ya es pública"})
                    return
                if not owner_token or not hmac.compare_digest(owner_token, st["owner_token"]):
                    self._send_json(403, {"error": "Solo quien colocó la clave puede cerrar sesión"})
                    return
                st["locked"] = False
                st["pin_hash"] = ""
                st["owner_token"] = ""
                st["empty_since"] = None
                grants.pop(room, None)
                rooms_snap = snapshot_rooms()

            broadcast_event("toast", {
                "room": room,
                "message": f"El chat {meta['nombre']} ahora está público; cualquiera puede ingresar.",
            })
            broadcast_event("rooms", {"rooms": rooms_snap})
            cookie_hdr = f"ca_grants={json.dumps(grants)}; Path=/; SameSite=Lax"
            self._send_json(200, {"ok": True}, [("Set-Cookie", cookie_hdr)])
            return

        if path == "/api/send":
            room = str(data.get("room", "general")).strip()
            nick = str(data.get("nick", "Anónimo")).strip()[:24] or "Anónimo"
            text = str(data.get("text", "")).strip()[:1000]
            meta = SALAS_MAP.get(room)
            if not meta or not text:
                self._send_json(400, {"error": "Mensaje inválido"})
                return

            with LOCK:
                st = ESTADOS_SALA[room]
                if meta["lockable"] and st["locked"]:
                    granted_hash = grants.get(room, "")
                    if not (granted_hash and hmac.compare_digest(granted_hash, st["pin_hash"])):
                        self._send_json(403, {"error": "No tienes acceso a esta sala privada"})
                        return
                SESIONES_ACTIVAS[sid] = {"sala": room, "last_seen": now}
                msg = {
                    "id": uuid.uuid4().hex[:8],
                    "room": room,
                    "nick": nick,
                    "text": text,
                    "hora": time.strftime("%H:%M"),
                }
                MENSAJES[room].append(msg)
                if len(MENSAJES[room]) > 200:
                    MENSAJES[room] = MENSAJES[room][-200:]

            broadcast_event("message", msg)
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"error": "Ruta no encontrada"})


def main():
    threading.Thread(target=verificar_inactividad_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PUERTO_DEFAULT), Handler)
    print(f"ChatAnonymos escuchando en 0.0.0.0:{PUERTO_DEFAULT}")
    server.serve_forever()


if __name__ == "__main__":
    main()