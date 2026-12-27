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
AUDIO_NOTIF = BASE_DIR / "notif.mp3"
AUDIO_BUZZ = BASE_DIR / "msn_zumbido.mp3"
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
CONTADOR_USUARIOS = 0
MENSAJES = {s["id"]: [] for s in SALAS_META}
CLIENTES_SSE = []
SESIONES_ACTIVAS = {}  # sid -> {"sala": str, "nick": str, "num": int, "last_seen": float}

ESTADOS_SALA = {
    s["id"]: {"locked": False, "pin_hash": "", "owner_token": "", "owner_sid": "", "empty_since": None}
    for s in SALAS_META
}


def hash_pin(pin: str) -> str:
    return hashlib.sha256(pin.encode("utf-8")).hexdigest()


def make_owner_token() -> str:
    return hmac.new(os.urandom(16), str(time.time()).encode("utf-8"), hashlib.sha256).hexdigest()


def ensure_session(sid: str):
    global CONTADOR_USUARIOS
    now = time.time()
    if sid not in SESIONES_ACTIVAS:
        CONTADOR_USUARIOS += 1
        num = CONTADOR_USUARIOS
        SESIONES_ACTIVAS[sid] = {
            "sala": "general",
            "nick": f"Anónimo #{num}",
            "num": num,
            "last_seen": now,
        }
    else:
        SESIONES_ACTIVAS[sid]["last_seen"] = now
    return SESIONES_ACTIVAS[sid]


def snapshot_rooms():
    now = time.time()
    out = []
    for meta in SALAS_META:
        rid = meta["id"]
        st = ESTADOS_SALA[rid]
        active_users = [
            s["nick"] for s in SESIONES_ACTIVAS.values()
            if s["sala"] == rid and (now - s["last_seen"]) <= 25
        ]
        out.append({
            "id": rid,
            "nombre": meta["nombre"],
            "color": meta["color"],
            "lockable": meta["lockable"],
            "locked": bool(meta["lockable"] and st["locked"]),
            "usuarios": len(active_users),
            "lista_usuarios": active_users,
        })
    return out


def broadcast_event(event_name: str, payload: dict):
    data = json.dumps(payload, ensure_ascii=False)
    frame = f"event: {event_name}\ndata: {data}\n\n".encode("utf-8")
    with LOCK:
        for client in list(CLIENTES_SSE):
            with client["lock"]:
                client["queue"].append(frame)


def mantenimiento_loop():
    while True:
        time.sleep(2)
        now = time.time()
        eventos = []
        with LOCK:
            stale = [sid for sid, info in SESIONES_ACTIVAS.items() if (now - info["last_seen"]) > 30]
            if stale:
                for sid in stale:
                    del SESIONES_ACTIVAS[sid]
                eventos.append(("rooms", {"rooms": snapshot_rooms()}))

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
                    if info["sala"] == rid and (now - info["last_seen"]) <= 25
                ]
                if len(occupants) == 0:
                    if st["empty_since"] is None:
                        st["empty_since"] = now
                    elif (now - st["empty_since"]) >= AUTODESBLOQUEO_SEGUNDOS:
                        st["locked"] = False
                        st["pin_hash"] = ""
                        st["owner_token"] = ""
                        st["owner_sid"] = ""
                        st["empty_since"] = None
                        eventos.append(("toast", {"room": rid, "message": f"{meta['nombre']} 🔓"}))
                        eventos.append(("rooms", {"rooms": snapshot_rooms()}))
                else:
                    st["empty_since"] = None

            for rid, msgs in MENSAJES.items():
                keep = []
                for m in msgs:
                    exp = m.get("expires_at")
                    if exp and now >= exp:
                        eventos.append(("delete", {"room": rid, "id": m["id"]}))
                    else:
                        keep.append(m)
                if len(keep) != len(msgs):
                    MENSAJES[rid] = keep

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
    --panel: rgba(11, 19, 36, 0.9);
    --panel-2: rgba(16, 26, 48, 0.94);
    --line: rgba(56, 189, 248, 0.22);
    --cyan: #00f5d4;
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
      radial-gradient(circle at 12% 0%, rgba(0, 245, 212, 0.08), transparent 40%),
      radial-gradient(circle at 88% 100%, rgba(56, 189, 248, 0.09), transparent 45%),
      linear-gradient(180deg, #050811 0%, #070d1a 100%);
  }

  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    background: var(--panel);
    backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--line);
  }
  .brand { font-size: 14px; font-weight: 700; letter-spacing: .06em; color: var(--cyan); }
  .row { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }

  input, textarea, select, button {
    border-radius: 12px;
    border: 1px solid var(--line);
    color: var(--text);
    background: rgba(5, 10, 20, 0.85);
    outline: none;
  }
  input:focus, textarea:focus, select:focus { border-color: var(--cyan); }

  button.ico {
    width: 42px;
    height: 42px;
    padding: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 18px;
    cursor: pointer;
    background: rgba(15, 25, 46, 0.92);
    transition: transform .12s ease, border-color .15s ease;
  }
  button.ico:active { transform: scale(.94); }
  button.ico.send { background: linear-gradient(135deg, rgba(0,245,212,.25), rgba(56,189,248,.25)); border-color: rgba(0,245,212,.55); }
  button.ico.danger { background: rgba(255,59,92,.2); border-color: rgba(255,59,92,.6); }
  button.ico.buzz { background: rgba(168,85,247,.22); border-color: rgba(192,132,252,.6); }
  button.ico.ok { background: rgba(34,197,94,.2); border-color: rgba(34,197,94,.6); }

  #nick { height: 38px; width: 138px; padding: 0 10px; font-size: 12px; }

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
    gap: 6px;
    min-height: 36px;
    padding: 4px 11px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.85);
    white-space: nowrap;
    cursor: pointer;
    font-size: 12px;
  }
  .room-btn.active { border-color: var(--cyan); box-shadow: 0 0 12px rgba(0, 245, 212, 0.25); }
  .dot { width: 9px; height: 9px; border-radius: 50%; flex: none; }
  .lock-red { color: #fda4af; text-shadow: 0 0 8px #ff3b5c; }
  .lock-green { color: #86efac; text-shadow: 0 0 8px #22c55e; }

  .room-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 6px 12px;
    background: var(--panel-2);
    border-bottom: 1px solid var(--line);
    flex-wrap: wrap;
  }
  .online-strip {
    display: flex;
    gap: 6px;
    align-items: center;
    overflow-x: auto;
    padding: 5px 12px;
    font-size: 11px;
    color: var(--muted);
    background: rgba(7, 13, 26, 0.85);
    border-bottom: 1px solid rgba(56, 189, 248, 0.12);
    scrollbar-width: none;
  }
  .online-strip::-webkit-scrollbar { display: none; }
  .user-pill {
    padding: 2px 8px;
    border-radius: 999px;
    border: 1px solid rgba(0, 245, 212, 0.28);
    background: rgba(0, 245, 212, 0.08);
    color: var(--text);
    white-space: nowrap;
  }

  #messages {
    flex: 1;
    overflow-y: auto;
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .msg {
    position: relative;
    max-width: 85%;
    padding: 9px 12px;
    border-radius: 14px;
    background: rgba(15, 25, 46, 0.92);
    border: 1px solid rgba(56, 189, 248, 0.18);
    user-select: none;
    touch-action: pan-y;
    white-space: pre-wrap;
    word-break: break-word;
    font-size: 13px;
  }
  .msg.mine { align-self: flex-end; background: rgba(0, 245, 212, 0.1); border-color: rgba(0, 245, 212, 0.35); }
  .msg.buzz-msg { background: rgba(168, 85, 247, 0.14); border-color: rgba(192, 132, 252, 0.45); }
  .msg-head { display: flex; justify-content: space-between; gap: 10px; font-size: 10px; color: var(--muted); margin-bottom: 4px; }
  .msg img { max-width: 100%; max-height: 260px; border-radius: 10px; display: block; }
  .msg audio { width: 100%; max-width: 280px; }
  .ttl-badge { color: #fca5a5; font-weight: 700; }

  .upload-card {
    display: flex;
    align-items: center;
    gap: 10px;
    max-width: 85%;
    padding: 9px 12px;
    border-radius: 14px;
    background: rgba(10, 22, 40, 0.92);
    border: 1px dashed rgba(0, 245, 212, 0.45);
    font-size: 12px;
  }
  .mini-ring {
    width: 34px;
    height: 34px;
    flex: none;
    border-radius: 50%;
    background: conic-gradient(var(--cyan) calc(var(--pct, 0) * 1%), rgba(56,189,248,.16) 0);
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .mini-ring-inner {
    width: 24px;
    height: 24px;
    border-radius: 50%;
    background: #070d1a;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 9px;
    font-weight: 700;
    color: var(--cyan);
  }
  .upload-meta { min-width: 0; }
  .upload-name { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 220px; color: var(--text); }
  .upload-sub { font-size: 10px; color: var(--muted); }

  .delete-chip {
    position: absolute;
    top: -14px;
    right: 6px;
    z-index: 20;
    width: 34px;
    height: 34px;
    font-size: 15px;
    border-radius: 50%;
  }

  .shake { animation: shakeAnim .45s ease; }
  @keyframes shakeAnim {
    0%, 100% { transform: translate(0, 0); }
    20% { transform: translate(-8px, 4px); }
    40% { transform: translate(8px, -4px); }
    60% { transform: translate(-6px, -3px); }
    80% { transform: translate(6px, 3px); }
  }

  .composer-wrap {
    background: var(--panel);
    backdrop-filter: blur(12px);
    border-top: 1px solid var(--line);
    padding: 8px 10px;
  }
  .media-drawer {
    display: none;
    gap: 8px;
    align-items: center;
    margin-bottom: 8px;
    flex-wrap: wrap;
  }
  .media-drawer.open { display: flex; }
  #ttlSelect { height: 42px; padding: 0 8px; font-size: 12px; }

  .composer { display: flex; gap: 6px; align-items: flex-end; }
  #msgInput {
    flex: 1;
    min-height: 42px;
    max-height: 42vh;
    padding: 10px 12px;
    font-size: 13px;
    resize: none;
    overflow-y: auto;
    line-height: 1.4;
  }

  .buzz-banner {
    position: fixed;
    top: 22%;
    left: 50%;
    transform: translate(-50%, 0);
    padding: 10px 20px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.34);
    backdrop-filter: blur(6px);
    border: 1px solid rgba(0, 245, 212, 0.45);
    color: var(--cyan);
    font-size: 14px;
    font-weight: 700;
    z-index: 9999;
    opacity: 1;
    transition: opacity .6s ease, transform .6s ease;
    pointer-events: none;
  }
  .buzz-banner.fade { opacity: 0; transform: translate(-50%, -10px); }

  .toast {
    position: fixed;
    top: 16px;
    right: 16px;
    padding: 9px 13px;
    border-radius: 12px;
    background: rgba(11, 19, 36, 0.72);
    backdrop-filter: blur(8px);
    border: 1px solid rgba(0, 245, 212, 0.45);
    color: var(--text);
    font-size: 12px;
    z-index: 9998;
    transition: opacity .7s ease;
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
    max-width: 300px;
    padding: 16px;
    border-radius: 16px;
    background: var(--panel-2);
    border: 1px solid var(--line);
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  #modalPin { height: 42px; padding: 0 12px; font-size: 16px; text-align: center; }
</style>
</head>
<body>
  <header>
    <div class="brand">ChatAnonymos</div>
    <div class="row">
      <input id="nick" type="text" maxlength="24" aria-label="Usuario">
      <button type="button" class="ico" id="btnSound" title="Audio">🔊</button>
    </div>
  </header>

  <nav class="rooms" id="roomsBar"></nav>

  <div class="room-bar">
    <div class="row" id="roomStatus"></div>
    <div class="row" id="roomActions"></div>
  </div>

  <div class="online-strip" id="onlineStrip"></div>

  <div id="messages"></div>

  <div class="composer-wrap">
    <div class="media-drawer" id="mediaDrawer">
      <button type="button" class="ico" id="btnImage" title="Imagen">🖼️</button>
      <button type="button" class="ico" id="btnCamera" title="Cámara">📷</button>
      <button type="button" class="ico" id="btnMusic" title="Audio">🎵</button>
      <select id="ttlSelect" title="⏳">
        <option value="0">∞</option>
        <option value="5">5s</option>
        <option value="10">10s</option>
        <option value="30">30s</option>
        <option value="60">60s</option>
      </select>
    </div>
    <form class="composer" id="sendForm">
      <button type="button" class="ico" id="btnMediaToggle" title="+">＋</button>
      <textarea id="msgInput" rows="1"></textarea>
      <button type="submit" class="ico send" title="Enviar">➤</button>
      <button type="button" class="ico buzz" id="btnBuzz" title="Zumbido">⚡</button>
    </form>
    <input id="fileImage" type="file" accept="image/*" hidden>
    <input id="fileCamera" type="file" accept="image/*" capture="environment" hidden>
    <input id="fileMusic" type="file" accept="audio/*" hidden>
  </div>

  <div class="modal-backdrop" id="modalBackdrop">
    <div class="modal">
      <div id="modalIcon" style="font-size:24px;text-align:center;">🔐</div>
      <input id="modalPin" type="password" autocomplete="off">
      <div class="row" style="justify-content:center;">
        <button type="button" class="ico" id="modalCancel" title="Cancelar">✕</button>
        <button type="button" class="ico ok" id="modalConfirm" title="OK">✓</button>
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
};

const audioNotif = new Audio("/notif.mp3");
const audioBuzz = new Audio("/msn_zumbido.mp3");

function saveOwners() {
  localStorage.setItem("ca_owner_tokens", JSON.stringify(state.ownerTokens));
}

function showToast(text, ms = 2200) {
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
  el.textContent = `⚡ ${nick}`;
  document.body.appendChild(el);
  setTimeout(() => el.classList.add("fade"), 1400);
  setTimeout(() => el.remove(), 2000);
}

function playSound(aud) {
  if (!state.soundOn) return;
  aud.currentTime = 0;
  aud.play().catch(() => {});
}

function upsertUploadCard(info) {
  if (info.room !== state.currentRoom) return;
  const box = document.getElementById("messages");
  const id = `up_${info.upload_id}`;
  let card = document.getElementById(id);

  if (info.done) {
    if (card) card.remove();
    return;
  }

  if (!card) {
    card = document.createElement("div");
    card.id = id;
    card.className = "upload-card" + (info.sender_sid === state.sid ? " msg mine" : "");
    card.innerHTML = `
      <div class="mini-ring" style="--pct:0"><div class="mini-ring-inner">0%</div></div>
      <div class="upload-meta">
        <div class="upload-name"></div>
        <div class="upload-sub"></div>
      </div>
    `;
    box.appendChild(card);
  }

  const pct = Math.max(0, Math.min(100, Math.round(info.pct || 0)));
  const ring = card.querySelector(".mini-ring");
  const inner = card.querySelector(".mini-ring-inner");
  const nameEl = card.querySelector(".upload-name");
  const subEl = card.querySelector(".upload-sub");

  ring.style.setProperty("--pct", pct);
  inner.textContent = `${pct}%`;
  nameEl.textContent = info.filename || "archivo";
  subEl.textContent = `${info.nick || "Anónimo"} · ${pct}%`;
  box.scrollTop = box.scrollHeight;
}

function getRoomMeta(id) {
  return state.rooms.find(r => r.id === id) || { id, nombre: id, color: "#38bdf8", lockable: false, locked: false, usuarios: 0, lista_usuarios: [] };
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
      const lock = document.createElement("span");
      lock.className = r.locked ? "lock-red" : "lock-green";
      lock.textContent = r.locked ? "🔒" : "🔓";
      btn.appendChild(lock);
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
  const onlineEl = document.getElementById("onlineStrip");
  actionsEl.innerHTML = "";

  const lockIcon = r.lockable ? `<span class="${r.locked ? "lock-red" : "lock-green"}">${r.locked ? "🔒" : "🔓"}</span>` : "";
  statusEl.innerHTML = `<span class="dot" style="background:${r.color}"></span><strong style="font-size:13px">${r.nombre}</strong>${lockIcon}<span style="font-size:12px;color:var(--muted)">● ${r.usuarios}</span>`;

  onlineEl.innerHTML = "";
  for (const u of (r.lista_usuarios || [])) {
    const p = document.createElement("span");
    p.className = "user-pill";
    p.textContent = `● ${u}`;
    onlineEl.appendChild(p);
  }

  const clearBtn = document.createElement("button");
  clearBtn.type = "button";
  clearBtn.className = "ico";
  clearBtn.title = "Limpiar";
  clearBtn.textContent = "🧹";
  clearBtn.onclick = () => clearRoomMessages(r.id);
  actionsEl.appendChild(clearBtn);

  if (r.lockable) {
    const isOwner = Boolean(r.locked && state.ownerTokens[r.id]);
    if (!r.locked) {
      const lockBtn = document.createElement("button");
      lockBtn.type = "button";
      lockBtn.className = "ico";
      lockBtn.title = "Bloquear";
      lockBtn.textContent = "🔐";
      lockBtn.onclick = () => openModal("lock", r.id);
      actionsEl.appendChild(lockBtn);
    } else if (isOwner) {
      const logoutBtn = document.createElement("button");
      logoutBtn.type = "button";
      logoutBtn.className = "ico danger";
      logoutBtn.title = "Abrir";
      logoutBtn.textContent = "⎋";
      logoutBtn.onclick = () => logoutRoom(r.id);
      actionsEl.appendChild(logoutBtn);
    }
  }
}

function openModal(mode, roomId) {
  state.modalMode = mode;
  state.modalRoom = roomId;
  document.getElementById("modalIcon").textContent = mode === "lock" ? "🔐" : "🔑";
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
      showToast(data.error || "🔒");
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
    showToast(data.error || "✕");
    return;
  }
  delete state.ownerTokens[roomId];
  saveOwners();
  renderRoomBar();
}

async function clearRoomMessages(roomId) {
  await fetch("/api/room/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room: roomId }),
  });
}

async function deleteMessage(msgId) {
  await fetch("/api/message/delete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room: state.currentRoom, id: msgId }),
  });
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
    showToast(data.error || "✕");
    return;
  }
  if (data.sid) state.sid = data.sid;
  if (data.nick && !document.getElementById("nick").value) {
    document.getElementById("nick").value = data.nick;
  }
  state.currentRoom = roomId;
  renderRooms();
  renderMessages(data.messages || []);
}

function renderMessages(list) {
  const box = document.getElementById("messages");
  box.innerHTML = "";
  for (const m of list) appendMessageNode(m, false);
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
  const ttlTxt = m.expires_at ? ` <span class="ttl-badge" data-exp="${m.expires_at}">⏳</span>` : "";
  head.innerHTML = `<span>${escapeHtml(m.nick)} · ${escapeHtml(m.hora)}</span>${ttlTxt}`;
  div.appendChild(head);

  if (m.type === "buzz") {
    const b = document.createElement("div");
    b.textContent = "⚡";
    div.appendChild(b);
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
        chip.className = "ico danger delete-chip";
        chip.textContent = "🗑";
        chip.onclick = (ev) => {
          ev.stopPropagation();
          deleteMessage(m.id);
        };
        div.appendChild(chip);
      }, 460);
    };
    const cancelPress = () => { if (timer) clearTimeout(timer); };
    div.addEventListener("pointerdown", startPress);
    div.addEventListener("pointerup", cancelPress);
    div.addEventListener("pointerleave", cancelPress);
    div.addEventListener("pointercancel", cancelPress);
  }

  box.appendChild(div);
  box.scrollTop = box.scrollHeight;

  if (shouldPlay && !isMine) {
    if (m.type === "buzz") {
      document.body.classList.remove("shake");
      void document.body.offsetWidth;
      document.body.classList.add("shake");
      showBuzzBanner(m.nick);
      playSound(audioBuzz);
    } else {
      playSound(audioNotif);
    }
  } else if (shouldPlay && isMine && m.type === "buzz") {
    document.body.classList.remove("shake");
    void document.body.offsetWidth;
    document.body.classList.add("shake");
    showBuzzBanner(m.nick);
  }
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}

setInterval(() => {
  const now = Date.now() / 1000;
  document.querySelectorAll(".ttl-badge[data-exp]").forEach(el => {
    const left = Math.max(0, Math.ceil(parseFloat(el.dataset.exp) - now));
    el.textContent = `⏳ ${left}s`;
  });
}, 500);

function reportUploadProgress(uploadId, room, nick, filename, pct, done = false) {
  upsertUploadCard({ upload_id: uploadId, room, sender_sid: state.sid, nick, filename, pct, done });
  fetch("/api/upload/progress", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ upload_id: uploadId, room, nick, filename, pct, done }),
  }).catch(() => {});
}

function sendPayload(payload, uploadCtx = null) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/send");
    xhr.setRequestHeader("Content-Type", "application/json");
    if (uploadCtx) {
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) {
          const pct = 15 + Math.round((e.loaded / e.total) * 80);
          reportUploadProgress(uploadCtx.uploadId, payload.room, payload.nick, uploadCtx.filename, pct, false);
        }
      };
    }
    xhr.onload = () => {
      if (uploadCtx) {
        reportUploadProgress(uploadCtx.uploadId, payload.room, payload.nick, uploadCtx.filename, 100, true);
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        try {
          const err = JSON.parse(xhr.responseText);
          showToast(err.error || "✕");
        } catch {
          showToast("✕");
        }
        resolve(false);
      } else {
        resolve(true);
      }
    };
    xhr.onerror = () => {
      if (uploadCtx) {
        reportUploadProgress(uploadCtx.uploadId, payload.room, payload.nick, uploadCtx.filename, 100, true);
      }
      showToast("✕");
      resolve(false);
    };
    xhr.send(JSON.stringify(payload));
  });
}

const msgInput = document.getElementById("msgInput");
function autoGrow() {
  msgInput.style.height = "42px";
  msgInput.style.height = Math.min(msgInput.scrollHeight, window.innerHeight * 0.42) + "px";
}
msgInput.addEventListener("input", autoGrow);

document.getElementById("nick").addEventListener("change", async (e) => {
  const nick = e.target.value.trim();
  if (!nick) return;
  await fetch("/api/nick", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ nick }),
  });
});

document.getElementById("btnMediaToggle").onclick = () => {
  document.getElementById("mediaDrawer").classList.toggle("open");
};

document.getElementById("sendForm").onsubmit = async (e) => {
  e.preventDefault();
  const text = msgInput.value;
  if (!text.trim()) return;
  const ok = await sendPayload({
    room: state.currentRoom,
    nick: document.getElementById("nick").value.trim(),
    type: "text",
    text,
  });
  if (ok) {
    msgInput.value = "";
    autoGrow();
  }
};

document.getElementById("btnBuzz").onclick = () => {
  sendPayload({
    room: state.currentRoom,
    nick: document.getElementById("nick").value.trim(),
    type: "buzz",
  });
};

function bindMedia(btnId, inputId, type) {
  const btn = document.getElementById(btnId);
  const input = document.getElementById(inputId);
  btn.onclick = () => input.click();
  input.onchange = () => {
    const file = input.files && input.files[0];
    input.value = "";
    if (!file) return;

    const room = state.currentRoom;
    const nick = document.getElementById("nick").value.trim() || "Anónimo";
    const uploadId = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;

    document.getElementById("mediaDrawer").classList.remove("open");
    reportUploadProgress(uploadId, room, nick, file.name, 5, false);

    const reader = new FileReader();
    reader.onprogress = (ev) => {
      if (ev.lengthComputable) {
        const pct = Math.max(5, Math.min(15, Math.round((ev.loaded / ev.total) * 15)));
        reportUploadProgress(uploadId, room, nick, file.name, pct, false);
      }
    };
    reader.onload = async () => {
      const ttl = type === "image" ? parseInt(document.getElementById("ttlSelect").value || "0", 10) : 0;
      await sendPayload(
        { room, nick, type, data_url: reader.result, ttl },
        { uploadId, filename: file.name }
      );
    };
    reader.onerror = () => {
      reportUploadProgress(uploadId, room, nick, file.name, 100, true);
      showToast("✕");
    };
    reader.readAsDataURL(file);
  };
}

bindMedia("btnImage", "fileImage", "image");
bindMedia("btnCamera", "fileCamera", "image");
bindMedia("btnMusic", "fileMusic", "audio");

document.getElementById("btnSound").onclick = () => {
  state.soundOn = !state.soundOn;
  document.getElementById("btnSound").textContent = state.soundOn ? "🔊" : "🔇";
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
  es.addEventListener("upload", (e) => {
    upsertUploadCard(JSON.parse(e.data));
  });
  es.addEventListener("message", (e) => {
    const m = JSON.parse(e.data);
    if (m.room === state.currentRoom) appendMessageNode(m, true);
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
    if (d.room === state.currentRoom) document.getElementById("messages").innerHTML = "";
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


def valid_data_url(val: str, prefix: str) -> bool:
    if not isinstance(val, str) or not val.startswith(prefix) or ";base64," not in val:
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

    def _can_access_room(self, room: str, sid: str, grants: dict) -> bool:
        meta = SALAS_MAP.get(room)
        if not meta:
            return False
        st = ESTADOS_SALA[room]
        if not (meta["lockable"] and st["locked"]):
            return True
        if st["owner_sid"] and st["owner_sid"] == sid:
            return True
        granted_hash = grants.get(room, "")
        return bool(granted_hash and hmac.compare_digest(granted_hash, st["pin_hash"]))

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

        with LOCK:
            ensure_session(sid)

        if path == "/":
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Set-Cookie", f"ca_sid={sid}; Path=/; SameSite=Lax")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/notif.mp3" and AUDIO_NOTIF.exists():
            body = AUDIO_NOTIF.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/msn_zumbido.mp3" and AUDIO_BUZZ.exists():
            body = AUDIO_BUZZ.read_bytes()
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
                    time.sleep(0.35)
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

        try:
            data = self._read_json()
        except Exception:
            self._send_json(400, {"error": "JSON inválido"})
            return

        if path == "/api/nick":
            nick = str(data.get("nick", "")).strip()[:24]
            if not nick:
                self._send_json(400, {"error": "Vacío"})
                return
            with LOCK:
                s = ensure_session(sid)
                s["nick"] = nick
                rooms_snap = snapshot_rooms()
            broadcast_event("rooms", {"rooms": rooms_snap})
            self._send_json(200, {"ok": True, "nick": nick})
            return

        if path == "/api/room/lock":
            room = str(data.get("room", "")).strip()
            pin = str(data.get("pin", "")).strip()
            meta = SALAS_MAP.get(room)
            if not meta or not meta["lockable"] or not pin:
                self._send_json(400, {"error": "✕"})
                return

            with LOCK:
                st = ESTADOS_SALA[room]
                if st["locked"]:
                    self._send_json(409, {"error": "🔒"})
                    return
                owner_token = make_owner_token()
                pin_h = hash_pin(pin)
                st["locked"] = True
                st["pin_hash"] = pin_h
                st["owner_token"] = owner_token
                st["owner_sid"] = sid
                st["empty_since"] = None
                grants[room] = pin_h
                s = ensure_session(sid)
                s["sala"] = room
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
                self._send_json(404, {"error": "✕"})
                return

            cookie_hdr = None
            with LOCK:
                st = ESTADOS_SALA[room]
                if meta["lockable"] and st["locked"]:
                    pin_ok = bool(pin and hmac.compare_digest(hash_pin(pin), st["pin_hash"]))
                    access_ok = self._can_access_room(room, sid, grants)
                    if not (pin_ok or access_ok):
                        self._send_json(403, {"error": "🔒", "needs_pin": True})
                        return
                    if pin_ok:
                        grants[room] = st["pin_hash"]
                        cookie_hdr = f"ca_grants={json.dumps(grants)}; Path=/; SameSite=Lax"

                s = ensure_session(sid)
                s["sala"] = room
                nick = s["nick"]
                msgs = list(MENSAJES[room])
                rooms_snap = snapshot_rooms()

            broadcast_event("rooms", {"rooms": rooms_snap})
            headers = [("Set-Cookie", cookie_hdr)] if cookie_hdr else None
            self._send_json(200, {"ok": True, "sid": sid, "nick": nick, "room": room, "messages": msgs}, headers)
            return

        if path == "/api/room/logout":
            room = str(data.get("room", "")).strip()
            owner_token = str(data.get("owner_token", "")).strip()
            meta = SALAS_MAP.get(room)
            if not meta or not meta["lockable"]:
                self._send_json(400, {"error": "✕"})
                return

            with LOCK:
                st = ESTADOS_SALA[room]
                if not st["locked"]:
                    self._send_json(400, {"error": "🔓"})
                    return
                if not owner_token or not hmac.compare_digest(owner_token, st["owner_token"]):
                    self._send_json(403, {"error": "✕"})
                    return
                st["locked"] = False
                st["pin_hash"] = ""
                st["owner_token"] = ""
                st["owner_sid"] = ""
                st["empty_since"] = None
                grants.pop(room, None)
                rooms_snap = snapshot_rooms()

            broadcast_event("toast", {"room": room, "message": f"{meta['nombre']} 🔓"})
            broadcast_event("rooms", {"rooms": rooms_snap})
            cookie_hdr = f"ca_grants={json.dumps(grants)}; Path=/; SameSite=Lax"
            self._send_json(200, {"ok": True}, [("Set-Cookie", cookie_hdr)])
            return

        if path == "/api/room/clear":
            room = str(data.get("room", "general")).strip()
            with LOCK:
                if not self._can_access_room(room, sid, grants):
                    self._send_json(403, {"error": "🔒"})
                    return
                MENSAJES[room].clear()

            broadcast_event("clear", {"room": room})
            self._send_json(200, {"ok": True})
            return

        if path == "/api/message/delete":
            room = str(data.get("room", "general")).strip()
            msg_id = str(data.get("id", "")).strip()
            if room not in MENSAJES or not msg_id:
                self._send_json(400, {"error": "✕"})
                return

            with LOCK:
                msgs = MENSAJES[room]
                target = next((m for m in msgs if m["id"] == msg_id), None)
                if not target or target.get("sender_sid") != sid:
                    self._send_json(403, {"error": "✕"})
                    return
                MENSAJES[room] = [m for m in msgs if m["id"] != msg_id]

            broadcast_event("delete", {"room": room, "id": msg_id})
            self._send_json(200, {"ok": True})
            return

        if path == "/api/upload/progress":
            room = str(data.get("room", "general")).strip()
            upload_id = str(data.get("upload_id", "")).strip()[:40]
            filename = str(data.get("filename", "archivo")).strip()[:80]
            pct = max(0, min(100, int(data.get("pct", 0) or 0)))
            done = bool(data.get("done", False))
            with LOCK:
                if not self._can_access_room(room, sid, grants):
                    self._send_json(403, {"error": "🔒"})
                    return
                s = ensure_session(sid)
                nick = str(data.get("nick", "")).strip()[:24] or s["nick"]
            broadcast_event("upload", {
                "upload_id": upload_id,
                "room": room,
                "sender_sid": sid,
                "nick": nick,
                "filename": filename,
                "pct": pct,
                "done": done,
            })
            self._send_json(200, {"ok": True})
            return

        if path == "/api/send":
            room = str(data.get("room", "general")).strip()
            msg_type = str(data.get("type", "text")).strip()
            text = str(data.get("text", ""))
            data_url = data.get("data_url", "")
            ttl = int(data.get("ttl", 0) or 0)

            with LOCK:
                if not self._can_access_room(room, sid, grants):
                    self._send_json(403, {"error": "🔒"})
                    return

                s = ensure_session(sid)
                s["sala"] = room
                nick = str(data.get("nick", "")).strip()[:24] or s["nick"]
                s["nick"] = nick

                if msg_type == "text":
                    if not text.strip():
                        self._send_json(400, {"error": "✕"})
                        return
                    ttl = 0
                elif msg_type == "buzz":
                    text = "⚡"
                    data_url = ""
                    ttl = 0
                elif msg_type == "image":
                    if not valid_data_url(data_url, "data:image/"):
                        self._send_json(400, {"error": "✕"})
                        return
                    ttl = max(0, min(ttl, 3600))
                elif msg_type == "audio":
                    if not valid_data_url(data_url, "data:audio/"):
                        self._send_json(400, {"error": "✕"})
                        return
                    ttl = 0
                else:
                    self._send_json(400, {"error": "✕"})
                    return

                msg = {
                    "id": uuid.uuid4().hex[:8],
                    "room": room,
                    "sender_sid": sid,
                    "nick": nick,
                    "type": msg_type,
                    "text": text,
                    "data_url": data_url,
                    "hora": time.strftime("%H:%M"),
                    "expires_at": (time.time() + ttl) if ttl > 0 else None,
                }
                MENSAJES[room].append(msg)
                if len(MENSAJES[room]) > 200:
                    MENSAJES[room] = MENSAJES[room][-200:]

            broadcast_event("message", msg)
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"error": "404"})


def main():
    threading.Thread(target=mantenimiento_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PUERTO_DEFAULT), Handler)
    print(f"ChatAnonymos escuchando en 0.0.0.0:{PUERTO_DEFAULT}")
    server.serve_forever()


if __name__ == "__main__":
    main()