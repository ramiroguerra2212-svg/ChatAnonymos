import base64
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
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent
AUDIO_FILE = BASE_DIR / "notif.mp3"
PUERTO_DEFAULT = int(os.environ.get("PORT", "8080"))
AUTODESBLOQUEO_SEGUNDOS = 60

SALAS_META = [
    {"id": "general", "nombre": "Principal", "color": "#00f5d4", "lockable": False},
    {"id": "rojo", "nombre": "Rojo", "color": "#ff4d6d", "lockable": True},
    {"id": "azul", "nombre": "Azul", "color": "#38bdf8", "lockable": True},
    {"id": "verde", "nombre": "Verde", "color": "#22c55e", "lockable": True},
    {"id": "morado", "nombre": "Morado", "color": "#a855f7", "lockable": True},
    {"id": "ambar", "nombre": "Ámbar", "color": "#f59e0b", "lockable": True},
]

SALAS_MAP = {s["id"]: s for s in SALAS_META}

LOCK = threading.Lock()
MENSAJES = {s["id"]: [] for s in SALAS_META}
CLIENTES_SSE = []
SESIONES_ACTIVAS = {}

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
                        eventos.append(("toast", {"room": rid, "message": f"{meta['nombre']} público"}))
                        eventos.append(("rooms", {"rooms": snapshot_rooms()}))
                else:
                    st["empty_since"] = None

        for ev_name, payload in eventos:
            broadcast_event(ev_name, payload)


HTML_PAGE = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, user-scalable=no">
<title>ChatAnonymos</title>
<style>
  :root {
    --bg: #050811;
    --panel: rgba(11, 19, 36, 0.88);
    --panel-2: rgba(17, 29, 54, 0.92);
    --line: rgba(56, 189, 248, 0.22);
    --cyan: #00f5d4;
    --blue: #38bdf8;
    --text: #e6f1ff;
    --muted: #7f9bb8;
    --danger: #ff3b5c;
    --ok: #22c55e;
  }
  * { box-sizing: border-box; font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, system-ui, sans-serif; -webkit-tap-highlight-color: transparent; }
  body {
    margin: 0;
    height: 100dvh;
    display: flex;
    flex-direction: column;
    color: var(--text);
    background:
      radial-gradient(circle at 15% 0%, rgba(0, 245, 212, 0.08), transparent 40%),
      radial-gradient(circle at 85% 100%, rgba(56, 189, 248, 0.09), transparent 45%),
      linear-gradient(180deg, #050811 0%, #070d1a 100%);
  }

  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 10px 14px;
    background: var(--panel);
    backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--line);
  }
  .brand {
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--cyan);
    text-transform: uppercase;
  }
  .controls { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }

  input, button {
    border-radius: 12px;
    border: 1px solid var(--line);
    min-height: 42px;
    padding: 8px 12px;
    font-size: 13px;
  }
  input {
    background: rgba(5, 10, 20, 0.85);
    color: var(--text);
    outline: none;
  }
  input:focus { border-color: var(--cyan); box-shadow: 0 0 0 2px rgba(0, 245, 212, 0.14); }

  button {
    background: linear-gradient(135deg, rgba(0, 245, 212, 0.2), rgba(56, 189, 248, 0.22));
    color: var(--text);
    font-weight: 600;
    cursor: pointer;
    transition: transform 0.12s ease, border-color 0.15s ease, background 0.15s ease;
  }
  button:active { transform: scale(0.96); }
  button.ghost { background: rgba(15, 23, 42, 0.85); color: var(--muted); }
  button.danger { background: rgba(255, 59, 92, 0.18); border-color: rgba(255, 59, 92, 0.55); color: #ff9eb0; }
  button.buzz { background: rgba(168, 85, 247, 0.22); border-color: rgba(192, 132, 252, 0.55); color: #e9d5ff; }

  .rooms {
    display: flex;
    gap: 8px;
    padding: 8px 12px;
    overflow-x: auto;
    background: rgba(6, 11, 22, 0.9);
    border-bottom: 1px solid var(--line);
    scrollbar-width: none;
  }
  .rooms::-webkit-scrollbar { display: none; }
  .room-btn {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    min-height: 38px;
    padding: 6px 12px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.85);
    white-space: nowrap;
  }
  .room-btn.active { border-color: var(--cyan); box-shadow: 0 0 14px rgba(0, 245, 212, 0.22); }
  .dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
  .lock-pill { font-size: 11px; padding: 2px 6px; border-radius: 999px; font-weight: 700; }
  .lock-red { color: #fda4af; background: rgba(255, 59, 92, 0.18); border: 1px solid #ff3b5c; box-shadow: 0 0 10px rgba(255, 59, 92, 0.65); }
  .lock-green { color: #86efac; background: rgba(34, 197, 94, 0.16); border: 1px solid #22c55e; }

  .room-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 14px;
    background: var(--panel-2);
    border-bottom: 1px solid var(--line);
    flex-wrap: wrap;
  }
  .room-meta { display: inline-flex; align-items: center; gap: 8px; font-size: 12px; color: var(--muted); }
  .room-meta strong { color: var(--text); }

  #messages {
    flex: 1;
    overflow-y: auto;
    padding: 14px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .msg {
    position: relative;
    max-width: 84%;
    padding: 10px 13px;
    border-radius: 14px;
    background: rgba(15, 25, 46, 0.92);
    border: 1px solid rgba(56, 189, 248, 0.18);
    user-select: none;
    touch-action: pan-y;
  }
  .msg.mine {
    align-self: flex-end;
    background: rgba(0, 245, 212, 0.1);
    border-color: rgba(0, 245, 212, 0.35);
  }
  .msg.buzz-msg {
    background: rgba(168, 85, 247, 0.14);
    border-color: rgba(192, 132, 252, 0.45);
  }
  .msg-head { font-size: 11px; color: var(--muted); margin-bottom: 4px; }
  .msg img { max-width: 100%; max-height: 260px; border-radius: 10px; display: block; }
  .msg audio { width: 100%; max-width: 280px; }

  .delete-chip {
    position: absolute;
    top: -12px;
    right: 8px;
    z-index: 20;
    min-height: 30px;
    padding: 4px 10px;
    font-size: 11px;
    border-radius: 999px;
  }

  .shake { animation: shakeAnim 0.45s ease; }
  @keyframes shakeAnim {
    0%, 100% { transform: translate(0, 0); }
    20% { transform: translate(-8px, 4px); }
    40% { transform: translate(8px, -4px); }
    60% { transform: translate(-6px, -3px); }
    80% { transform: translate(6px, 3px); }
  }

  .composer-wrap {
    position: relative;
    background: var(--panel);
    backdrop-filter: blur(12px);
    border-top: 1px solid var(--line);
    padding: 10px 12px;
  }
  .media-drawer {
    display: none;
    gap: 8px;
    margin-bottom: 8px;
    flex-wrap: wrap;
  }
  .media-drawer.open { display: flex; }
  .composer { display: flex; gap: 8px; align-items: center; }
  .composer input[type="text"] { flex: 1; min-width: 120px; }

  .buzz-banner {
    position: fixed;
    top: 22%;
    left: 50%;
    transform: translate(-50%, 0);
    padding: 12px 22px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.34);
    backdrop-filter: blur(6px);
    border: 1px solid rgba(0, 245, 212, 0.45);
    color: var(--cyan);
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    z-index: 9999;
    opacity: 1;
    transition: opacity 0.6s ease, transform 0.6s ease;
    pointer-events: none;
  }
  .buzz-banner.fade { opacity: 0; transform: translate(-50%, -10px); }

  .toast {
    position: fixed;
    top: 16px;
    right: 16px;
    padding: 10px 14px;
    border-radius: 12px;
    background: rgba(11, 19, 36, 0.72);
    backdrop-filter: blur(8px);
    border: 1px solid rgba(0, 245, 212, 0.45);
    color: var(--text);
    font-size: 12px;
    z-index: 9998;
    opacity: 1;
    transition: opacity 0.8s ease;
    pointer-events: none;
  }
  .toast.fade { opacity: 0; }

  .modal-backdrop {
    position: fixed;
    inset: 0;
    display: none;
    align-items: center;
    justify-content: center;
    padding: 16px;
    background: rgba(2, 6, 15, 0.72);
    backdrop-filter: blur(6px);
    z-index: 9500;
  }
  .modal-backdrop.show { display: flex; }
  .modal {
    width: 100%;
    max-width: 340px;
    padding: 16px;
    border-radius: 16px;
    background: var(--panel-2);
    border: 1px solid var(--line);
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
</style>
</head>
<body>
  <header>
    <div class="brand">ChatAnonymos</div>
    <div class="controls">
      <input id="nick" type="text" value="Anónimo" maxlength="24" style="width:118px;">
      <button type="button" class="ghost" id="btnSound">Sonido</button>
    </div>
  </header>

  <nav class="rooms" id="roomsBar"></nav>

  <div class="room-bar">
    <div class="room-meta" id="roomStatus"></div>
    <div class="controls" id="roomActions"></div>
  </div>

  <div id="messages"></div>

  <div class="composer-wrap">
    <div class="media-drawer" id="mediaDrawer">
      <button type="button" class="ghost" id="btnImage">Imagen</button>
      <button type="button" class="ghost" id="btnCamera">Foto</button>
      <button type="button" class="ghost" id="btnMusic">Música</button>
    </div>
    <form class="composer" id="sendForm">
      <button type="button" class="ghost" id="btnMediaToggle">+</button>
      <input id="msgInput" type="text" autocomplete="off" required>
      <button type="submit">Enviar</button>
      <button type="button" class="buzz" id="btnBuzz">Zumbido</button>
    </form>
    <input id="fileImage" type="file" accept="image/*" hidden>
    <input id="fileCamera" type="file" accept="image/*" capture="environment" hidden>
    <input id="fileMusic" type="file" accept="audio/*" hidden>
  </div>

  <div class="modal-backdrop" id="modalBackdrop">
    <div class="modal">
      <strong id="modalTitle">Clave</strong>
      <input id="modalPin" type="password" autocomplete="off">
      <div class="controls" style="justify-content:flex-end;">
        <button type="button" class="ghost" id="modalCancel">Cancelar</button>
        <button type="button" id="modalConfirm">Aceptar</button>
      </div>
    </div>
  </div>

<script>
const state = {
  sid: "",
  currentRoom: "general",
  rooms: [],
  soundOn: true,
  ownerTokens: JSON.parse(localStorage.getItem("ca_owner_tokens") || "{}"),
  modalMode: null,
  modalRoom: null,
  activeDeleteId: null,
};

const audio = new Audio("/notif.mp3");

function saveOwners() {
  localStorage.setItem("ca_owner_tokens", JSON.stringify(state.ownerTokens));
}

function showToast(text, ms = 2400) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = text;
  document.body.appendChild(el);
  setTimeout(() => el.classList.add("fade"), Math.max(400, ms - 700));
  setTimeout(() => el.remove(), ms);
}

function showBuzzBanner(nick) {
  const el = document.createElement("div");
  el.className = "buzz-banner";
  el.textContent = `Zumbido · ${nick}`;
  document.body.appendChild(el);
  setTimeout(() => el.classList.add("fade"), 1400);
  setTimeout(() => el.remove(), 2000);
}

function playNotif() {
  if (!state.soundOn) return;
  audio.currentTime = 0;
  audio.play().catch(() => {});
}

function triggerShake(nick) {
  document.body.classList.remove("shake");
  void document.body.offsetWidth;
  document.body.classList.add("shake");
  showBuzzBanner(nick || "Anónimo");
  playNotif();
}

function getRoomMeta(id) {
  return state.rooms.find(r => r.id === id) || { id, nombre: id, color: "#38bdf8", lockable: false, locked: false, usuarios: 0 };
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
      pill.textContent = r.locked ? "🔒" : "🔓";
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

  const pill = r.lockable
    ? `<span class="lock-pill ${r.locked ? "lock-red" : "lock-green"}">${r.locked ? "🔒" : "🔓"}</span>`
    : "";
  statusEl.innerHTML = `<span class="dot" style="background:${r.color}"></span><strong>${r.nombre}</strong>${pill}<span>${r.usuarios}</span>`;

  const clearBtn = document.createElement("button");
  clearBtn.type = "button";
  clearBtn.className = "ghost";
  clearBtn.textContent = "Limpiar";
  clearBtn.onclick = () => clearRoomMessages(r.id);
  actionsEl.appendChild(clearBtn);

  if (r.lockable) {
    const isOwner = Boolean(r.locked && state.ownerTokens[r.id]);
    if (!r.locked) {
      const lockBtn = document.createElement("button");
      lockBtn.type = "button";
      lockBtn.textContent = "Bloquear";
      lockBtn.onclick = () => openModal("lock", r.id);
      actionsEl.appendChild(lockBtn);
    } else if (isOwner) {
      const logoutBtn = document.createElement("button");
      logoutBtn.type = "button";
      logoutBtn.className = "danger";
      logoutBtn.textContent = "Cerrar sesión";
      logoutBtn.onclick = () => logoutRoom(r.id);
      actionsEl.appendChild(logoutBtn);
    }
  }
}

function openModal(mode, roomId) {
  state.modalMode = mode;
  state.modalRoom = roomId;
  document.getElementById("modalTitle").textContent = mode === "lock" ? "Clave" : "Acceso";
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
      showToast(data.error || "Error");
      return;
    }
    state.ownerTokens[roomId] = data.owner_token;
    saveOwners();
    closeModal();
    await enterRoom(roomId, pin);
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
    showToast(data.error || "Error");
    return;
  }
  delete state.ownerTokens[roomId];
  saveOwners();
  renderRoomBar();
}

async function clearRoomMessages(roomId) {
  const res = await fetch("/api/room/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room: roomId }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    showToast(data.error || "Error");
  }
}

async function deleteMessage(msgId) {
  const res = await fetch("/api/message/delete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room: state.currentRoom, id: msgId }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    showToast(data.error || "Error");
  }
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
    showToast(data.error || "Error");
    return;
  }
  if (data.sid) state.sid = data.sid;
  state.currentRoom = roomId;
  state.activeDeleteId = null;
  renderRooms();
  renderMessages(data.messages || []);
}

function renderMessages(list) {
  const box = document.getElementById("messages");
  box.innerHTML = "";
  for (const m of list) {
    appendMessageNode(m, false);
  }
  box.scrollTop = box.scrollHeight;
}

function appendMessageNode(m, shouldPlay = true) {
  const box = document.getElementById("messages");
  const isMine = Boolean(state.sid && m.sender_sid === state.sid);

  const div = document.createElement("div");
  div.className = "msg" + (isMine ? " mine" : "") + (m.type === "buzz" ? " buzz-msg" : "");
  div.dataset.msgId = m.id;

  const head = document.createElement("div");
  head.className = "msg-head";
  head.textContent = `${m.nick} · ${m.hora}`;
  div.appendChild(head);

  if (m.type === "buzz") {
    const body = document.createElement("div");
    body.textContent = "Zumbido";
    div.appendChild(body);
  } else if (m.type === "image") {
    const img = document.createElement("img");
    img.src = m.data_url;
    div.appendChild(img);
  } else if (m.type === "audio") {
    const aud = document.createElement("audio");
    aud.controls = true;
    aud.src = m.data_url;
    div.appendChild(aud);
  } else {
    const body = document.createElement("div");
    body.textContent = m.text || "";
    div.appendChild(body);
  }

  if (isMine) {
    let timer = null;
    const startPress = () => {
      timer = setTimeout(() => {
        document.querySelectorAll(".delete-chip").forEach(n => n.remove());
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "danger delete-chip";
        chip.textContent = "Eliminar";
        chip.onclick = (ev) => {
          ev.stopPropagation();
          deleteMessage(m.id);
        };
        div.appendChild(chip);
      }, 480);
    };
    const cancelPress = () => {
      if (timer) clearTimeout(timer);
    };
    div.addEventListener("pointerdown", startPress);
    div.addEventListener("pointerup", cancelPress);
    div.addEventListener("pointerleave", cancelPress);
    div.addEventListener("pointercancel", cancelPress);
  }

  box.appendChild(div);
  box.scrollTop = box.scrollHeight;

  if (shouldPlay) {
    if (m.type === "buzz") triggerShake(m.nick);
    else playNotif();
  }
}

async function postPayload(payload) {
  const res = await fetch("/api/send", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    showToast(data.error || "Error");
    return false;
  }
  return true;
}

function currentNick() {
  return document.getElementById("nick").value.trim() || "Anónimo";
}

document.getElementById("btnMediaToggle").onclick = () => {
  document.getElementById("mediaDrawer").classList.toggle("open");
};

document.getElementById("sendForm").onsubmit = async (e) => {
  e.preventDefault();
  const input = document.getElementById("msgInput");
  const text = input.value.trim();
  if (!text) return;
  const ok = await postPayload({ room: state.currentRoom, nick: currentNick(), type: "text", text });
  if (ok) input.value = "";
};

document.getElementById("btnBuzz").onclick = () => {
  postPayload({ room: state.currentRoom, nick: currentNick(), type: "buzz" });
};

function bindMedia(btnId, inputId, type, maxBytes) {
  const btn = document.getElementById(btnId);
  const input = document.getElementById(inputId);
  btn.onclick = () => input.click();
  input.onchange = () => {
    const file = input.files && input.files[0];
    input.value = "";
    if (!file) return;
    if (file.size > maxBytes) {
      showToast("Archivo grande");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      postPayload({ room: state.currentRoom, nick: currentNick(), type, data_url: reader.result });
      document.getElementById("mediaDrawer").classList.remove("open");
    };
    reader.readAsDataURL(file);
  };
}

bindMedia("btnImage", "fileImage", "image", 2_500_000);
bindMedia("btnCamera", "fileCamera", "image", 2_500_000);
bindMedia("btnMusic", "fileMusic", "audio", 4_500_000);

document.getElementById("btnSound").onclick = () => {
  state.soundOn = !state.soundOn;
  document.getElementById("btnSound").textContent = state.soundOn ? "Sonido" : "Silencio";
};

document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest(".delete-chip")) {
    document.querySelectorAll(".delete-chip").forEach(n => n.remove());
  }
});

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
      appendMessageNode(m, true);
    }
  });
  es.addEventListener("delete", (e) => {
    const d = JSON.parse(e.data);
    if (d.room === state.currentRoom) {
      const node = document.querySelector(`.msg[data-msg-id="${d.id}"]`);
      if (node) node.remove();
    }
  });
  es.addEventListener("clear", (e) => {
    const d = JSON.parse(e.data);
    if (d.room === state.currentRoom) {
      document.getElementById("messages").innerHTML = "";
    }
  });
  es.addEventListener("toast", (e) => {
    const data = JSON.parse(e.data);
    if (data.room && state.ownerTokens[data.room]) {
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


def valid_data_url(val: str, prefix: str, max_len: int) -> bool:
    if not isinstance(val, str) or len(val) > max_len:
        return False
    if not val.startswith(prefix) or ";base64," not in val:
        return False
    b64 = val.split(";base64,", 1)[1]
    try:
        base64.b64decode(b64, validate=True)
        return True
    except Exception:
        return False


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
        if length > 8_000_000:
            raise ValueError("Payload demasiado grande")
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
                self._send_json(400, {"error": "No bloqueable"})
                return
            if not pin:
                self._send_json(400, {"error": "Clave requerida"})
                return

            with LOCK:
                st = ESTADOS_SALA[room]
                if st["locked"]:
                    self._send_json(409, {"error": "Bloqueada"})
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
            self._send_json(200, {"ok": True, "sid": sid, "room": room, "messages": msgs}, headers)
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
                    self._send_json(400, {"error": "Ya pública"})
                    return
                if not owner_token or not hmac.compare_digest(owner_token, st["owner_token"]):
                    self._send_json(403, {"error": "Sin permiso"})
                    return
                st["locked"] = False
                st["pin_hash"] = ""
                st["owner_token"] = ""
                st["empty_since"] = None
                grants.pop(room, None)
                rooms_snap = snapshot_rooms()

            broadcast_event("toast", {"room": room, "message": f"{meta['nombre']} público"})
            broadcast_event("rooms", {"rooms": rooms_snap})
            cookie_hdr = f"ca_grants={json.dumps(grants)}; Path=/; SameSite=Lax"
            self._send_json(200, {"ok": True}, [("Set-Cookie", cookie_hdr)])
            return

        if path == "/api/room/clear":
            room = str(data.get("room", "general")).strip()
            meta = SALAS_MAP.get(room)
            if not meta:
                self._send_json(404, {"error": "Sala no encontrada"})
                return

            with LOCK:
                st = ESTADOS_SALA[room]
                if meta["lockable"] and st["locked"]:
                    granted_hash = grants.get(room, "")
                    if not (granted_hash and hmac.compare_digest(granted_hash, st["pin_hash"])):
                        self._send_json(403, {"error": "Bloqueada"})
                        return
                MENSAJES[room].clear()

            broadcast_event("clear", {"room": room})
            self._send_json(200, {"ok": True})
            return

        if path == "/api/message/delete":
            room = str(data.get("room", "general")).strip()
            msg_id = str(data.get("id", "")).strip()
            if room not in MENSAJES or not msg_id:
                self._send_json(400, {"error": "Datos inválidos"})
                return

            with LOCK:
                msgs = MENSAJES[room]
                target = next((m for m in msgs if m["id"] == msg_id), None)
                if not target:
                    self._send_json(404, {"error": "Mensaje no encontrado"})
                    return
                if target.get("sender_sid") != sid:
                    self._send_json(403, {"error": "Solo tu mensaje"})
                    return
                MENSAJES[room] = [m for m in msgs if m["id"] != msg_id]

            broadcast_event("delete", {"room": room, "id": msg_id})
            self._send_json(200, {"ok": True})
            return

        if path == "/api/send":
            room = str(data.get("room", "general")).strip()
            nick = str(data.get("nick", "Anónimo")).strip()[:24] or "Anónimo"
            msg_type = str(data.get("type", "text")).strip()
            text = str(data.get("text", "")).strip()[:1000]
            data_url = data.get("data_url", "")
            meta = SALAS_MAP.get(room)
            if not meta:
                self._send_json(404, {"error": "Sala no encontrada"})
                return

            if msg_type == "text":
                if not text:
                    self._send_json(400, {"error": "Vacío"})
                    return
            elif msg_type == "buzz":
                text = "Zumbido"
                data_url = ""
            elif msg_type == "image":
                if not valid_data_url(data_url, "data:image/", 3_600_000):
                    self._send_json(400, {"error": "Imagen inválida"})
                    return
            elif msg_type == "audio":
                if not valid_data_url(data_url, "data:audio/", 6_400_000):
                    self._send_json(400, {"error": "Audio inválido"})
                    return
            else:
                self._send_json(400, {"error": "Tipo inválido"})
                return

            with LOCK:
                st = ESTADOS_SALA[room]
                if meta["lockable"] and st["locked"]:
                    granted_hash = grants.get(room, "")
                    if not (granted_hash and hmac.compare_digest(granted_hash, st["pin_hash"])):
                        self._send_json(403, {"error": "Bloqueada"})
                        return
                SESIONES_ACTIVAS[sid] = {"sala": room, "last_seen": now}
                msg = {
                    "id": uuid.uuid4().hex[:8],
                    "room": room,
                    "sender_sid": sid,
                    "nick": nick,
                    "type": msg_type,
                    "text": text,
                    "data_url": data_url,
                    "hora": time.strftime("%H:%M"),
                }
                MENSAJES[room].append(msg)
                if len(MENSAJES[room]) > 120:
                    MENSAJES[room] = MENSAJES[room][-120:]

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