import argparse
import http.server
import json
import mimetypes
import os
import shutil
import socket
import socketserver
import subprocess
import threading
import time
import urllib.parse

PUERTO = 8080
ARCHIVO_HISTORIAL = os.path.expanduser("~/chat_lan_v4.json")
ARCHIVO_SONIDO = os.path.expanduser("~/notif.mp3")

LOCK = threading.Lock()
CLIENTES = []
MENSAJES = []

SALAS_COLORES = {
    "ChatAnonymos": "#38bdf8",
    "Azul": "#3b82f6",
    "Verde": "#22c55e",
    "Rojo": "#f43f5e",
    "Morado": "#a855f7",
    "Amarillo": "#f59e0b",
    "Cian": "#06b6d4",
}

def obtener_ip_local():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()

def cargar_historial():
    global MENSAJES
    if not os.path.exists(ARCHIVO_HISTORIAL):
        MENSAJES = []
        return
    try:
        with open(ARCHIVO_HISTORIAL, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                MENSAJES = data[-400:]
    except Exception:
        MENSAJES = []

def guardar_historial_locked():
    tmp = ARCHIVO_HISTORIAL + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(MENSAJES[-400:], f, ensure_ascii=False)
    os.replace(tmp, ARCHIVO_HISTORIAL)

def purgar_expirados_locked():
    ahora = time.time()
    expirados = []
    restantes = []
    for m in MENSAJES:
        exp = m.get("expira_en")
        if exp and ahora >= exp:
            expirados.append((m["id"], m.get("sala", "ChatAnonymos")))
        else:
            restantes.append(m)
    if expirados:
        MENSAJES[:] = restantes
        guardar_historial_locked()
    return expirados

def lista_online_locked(sala=None):
    ahora = time.time()
    vivos = []
    for c in CLIENTES:
        if ahora - c["ultimo_visto"] <= 12:
            if sala is None or c["sala"] == sala:
                vivos.append({"id": c["id"], "nombre": c["nombre"], "sala": c["sala"]})
    vistos = set()
    unicos = []
    for u in vivos:
        k = (u["nombre"], u["sala"])
        if k not in vistos:
            vistos.add(k)
            unicos.append(u)
    return unicos

def broadcast(payload, sala=None):
    raw = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
    with LOCK:
        for c in CLIENTES:
            if sala is None or c["sala"] == sala:
                c["cola"].append(raw)

def broadcast_online():
    with LOCK:
        todos = lista_online_locked()
    broadcast({"tipo": "online", "usuarios": todos})

def watcher_expiracion():
    while True:
        time.sleep(1)
        with LOCK:
            expirados = purgar_expirados_locked()
        for mid, sala in expirados:
            broadcast({"tipo": "borrar_mensaje", "id": mid, "sala": sala}, sala=sala)

def iniciar_tunel(puerto, motor):
    procs = []
    if motor in ("auto", "cloudflared") and shutil.which("cloudflared"):
        cmd = ["cloudflared", "tunnel", "--url", f"http://127.0.0.1:{puerto}"]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        procs.append(p)
        print("[TÚNEL] Iniciando cloudflared...")
        return procs

    if motor in ("auto", "ssh") and shutil.which("ssh"):
        cmd = [
            "ssh",
            "-o", "StrictHostKeyChecking=no",
            "-o", "ServerAliveInterval=30",
            "-R", f"80:127.0.0.1:{puerto}",
            "nokey@localhost.run",
        ]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        procs.append(p)
        print("[TÚNEL] Iniciando túnel SSH (localhost.run)...")
        return procs

    print("[TÚNEL] No se encontró 'cloudflared' ni 'ssh'. Instala cloudflared o openssh en Termux.")
    return procs

HTML_CHAT = r"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
  <title>ChatAnonymos</title>
  <style>
    :root {
      --bg: #090d16;
      --panel: #111827;
      --panel-2: #1f2937;
      --text: #f8fafc;
      --muted: #94a3b8;
      --acento: #38bdf8;
      --border: #263244;
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body {
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: radial-gradient(circle at top right, #1e293b 0%, var(--bg) 55%);
      color: var(--text);
      margin: 0;
      display: flex;
      flex-direction: column;
      height: 100dvh;
      overflow: hidden;
    }
    body.zumbando {
      animation: sacudir 0.45s cubic-bezier(.36,.07,.19,.97) both;
    }
    @keyframes sacudir {
      10%, 90% { transform: translate3d(-4px, 0, 0); }
      20%, 80% { transform: translate3d(6px, 0, 0); }
      30%, 50%, 70% { transform: translate3d(-8px, 0, 0); }
      40%, 60% { transform: translate3d(8px, 0, 0); }
    }

    header {
      background: rgba(17,24,39,.92);
      backdrop-filter: blur(10px);
      border-bottom: 1px solid var(--border);
      padding: .65rem .8rem;
      display: flex;
      flex-direction: column;
      gap: .5rem;
      z-index: 10;
    }
    .top-row {
      display: flex;
      align-items: center;
      gap: .4rem;
      justify-content: space-between;
      flex-wrap: wrap;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: .45rem;
      font-weight: 800;
      font-size: .98rem;
      letter-spacing: -.02em;
    }
    .dot-live {
      width: 9px;
      height: 9px;
      border-radius: 50%;
      background: #22c55e;
      box-shadow: 0 0 10px #22c55e;
    }
    .controls {
      display: flex;
      gap: .35rem;
      align-items: center;
      flex-wrap: wrap;
    }
    .chip-input {
      width: 100px;
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: .36rem .65rem;
      font-size: .82rem;
      outline: none;
    }
    .btn {
      border: 0;
      border-radius: 999px;
      padding: .4rem .68rem;
      font-size: .78rem;
      font-weight: 700;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: .25rem;
      transition: transform .1s ease, opacity .15s ease;
    }
    .btn:active { transform: scale(.94); }
    .btn-zumbido { background: #f59e0b; color: #111827; }
    .btn-limpiar { background: #334155; color: #f8fafc; }
    .btn-mute { background: var(--acento); color: #08121f; }
    .btn-mute.muted { background: #475569; color: #f8fafc; }

    .salas-row {
      display: flex;
      gap: .35rem;
      overflow-x: auto;
      padding-bottom: 2px;
      scrollbar-width: none;
    }
    .salas-row::-webkit-scrollbar { display: none; }
    .sala-pill {
      border: 1px solid var(--border);
      background: var(--panel-2);
      color: var(--text);
      border-radius: 999px;
      padding: .28rem .68rem;
      font-size: .78rem;
      font-weight: 700;
      white-space: nowrap;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: .35rem;
    }
    .sala-dot { width: 8px; height: 8px; border-radius: 50%; }
    .sala-pill.activa {
      border-color: var(--acento);
      box-shadow: 0 0 0 1px var(--acento) inset;
      background: rgba(255,255,255,.08);
    }

    .online-bar {
      background: rgba(9,13,22,.85);
      border-bottom: 1px solid var(--border);
      padding: .35rem .8rem;
      font-size: .76rem;
      color: var(--muted);
      display: flex;
      align-items: center;
      gap: .45rem;
      overflow-x: auto;
      white-space: nowrap;
    }
    .user-chip {
      background: rgba(34,197,94,.14);
      border: 1px solid rgba(34,197,94,.35);
      color: #86efac;
      padding: .15rem .5rem;
      border-radius: 999px;
      font-weight: 600;
      font-size: .72rem;
    }

    #banner {
      position: fixed;
      top: 5.3rem;
      left: 50%;
      transform: translateX(-50%);
      background: linear-gradient(135deg, #f59e0b, #ef4444);
      color: #fff;
      font-weight: 800;
      font-size: .9rem;
      padding: .55rem 1.1rem;
      border-radius: 999px;
      box-shadow: 0 10px 30px rgba(0,0,0,.5);
      display: none;
      z-index: 90;
    }
    #banner.ver { display: block; }

    #lista {
      flex: 1;
      overflow-y: auto;
      padding: .9rem .8rem;
      display: flex;
      flex-direction: column;
      gap: .65rem;
    }
    .msg-row {
      display: flex;
      gap: .45rem;
      align-items: flex-end;
      max-width: 88%;
      position: relative;
      user-select: none;
      -webkit-user-select: none;
    }
    .msg-row.mio {
      align-self: flex-end;
      flex-direction: row-reverse;
    }
    .avatar {
      width: 28px;
      height: 28px;
      border-radius: 50%;
      display: grid;
      place-items: center;
      font-size: .72rem;
      font-weight: 800;
      color: #0b1120;
      flex-shrink: 0;
    }
    .burbuja {
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 16px 16px 16px 4px;
      padding: .55rem .78rem;
      min-width: 110px;
      box-shadow: 0 4px 12px rgba(0,0,0,.2);
    }
    .msg-row.mio .burbuja {
      background: var(--acento);
      color: #08121f;
      border-color: transparent;
      border-radius: 16px 16px 4px 16px;
    }
    .meta {
      font-size: .68rem;
      opacity: .78;
      margin-bottom: .18rem;
      font-weight: 700;
    }
    .cuerpo {
      font-size: .96rem;
      line-height: 1.35;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .foto-img {
      display: block;
      max-width: 240px;
      max-height: 280px;
      border-radius: 12px;
      margin-top: .25rem;
      object-fit: cover;
    }
    .ttl-badge {
      display: inline-block;
      margin-top: .28rem;
      font-size: .7rem;
      font-weight: 700;
      padding: .14rem .45rem;
      border-radius: 999px;
      background: rgba(0,0,0,.28);
      color: #fde68a;
    }
    .audio-wrap audio {
      height: 36px;
      max-width: 230px;
      margin-top: .25rem;
      display: block;
    }
    .trash-btn {
      align-self: center;
      background: #dc2626;
      color: #fff;
      border: 0;
      width: 34px;
      height: 34px;
      border-radius: 50%;
      font-size: .95rem;
      cursor: pointer;
      display: none;
      place-items: center;
      box-shadow: 0 6px 16px rgba(0,0,0,.4);
      flex-shrink: 0;
    }
    .msg-row.show-trash .trash-btn { display: grid; }

    /* Modal selector de cámara */
    #camModal {
      position: fixed;
      inset: 0;
      background: rgba(2,6,23,.78);
      display: none;
      place-items: center;
      padding: 1rem;
      z-index: 100;
    }
    #camModal.open { display: grid; }
    .cam-card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 1rem;
      width: 100%;
      max-width: 320px;
      display: grid;
      gap: .6rem;
    }
    .cam-card h3 { margin: 0 0 .2rem; font-size: 1rem; }
    .cam-opt {
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: .75rem;
      font-size: .92rem;
      font-weight: 700;
      cursor: pointer;
      text-align: left;
    }
    .cam-cancel {
      background: transparent;
      color: var(--muted);
      border: 0;
      padding: .4rem;
      font-weight: 700;
      cursor: pointer;
    }

    .ttl-bar {
      background: rgba(17,24,39,.92);
      border-top: 1px solid var(--border);
      padding: .35rem .75rem;
      display: flex;
      align-items: center;
      gap: .5rem;
      font-size: .76rem;
      color: var(--muted);
    }
    .ttl-bar select {
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: .22rem .45rem;
      font-size: .76rem;
    }

    form {
      background: rgba(17,24,39,.95);
      padding: .55rem .65rem calc(.55rem + env(safe-area-inset-bottom));
      display: flex;
      gap: .4rem;
      align-items: center;
    }
    #texto {
      flex: 1;
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: .66rem .9rem;
      font-size: .95rem;
      outline: none;
    }
    .icon-btn {
      width: 40px;
      height: 40px;
      border-radius: 50%;
      border: 0;
      display: grid;
      place-items: center;
      font-size: 1rem;
      font-weight: 800;
      cursor: pointer;
      flex-shrink: 0;
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
    }
    #btnEnviar {
      background: var(--acento);
      color: #08121f;
      border: 0;
    }
  </style>
</head>
<body>
  <header>
    <div class="top-row">
      <div class="brand">
        <span class="dot-live" id="dotLive"></span>
        <span>ChatAnonymos</span>
      </div>
      <div class="controls">
        <input id="nombre" class="chip-input" placeholder="Tu nombre" maxlength="20">
        <button id="btnZumbido" class="btn btn-zumbido" type="button">Zumbido</button>
        <button id="btnLimpiar" class="btn btn-limpiar" type="button">Limpiar</button>
        <button id="btnMute" class="btn btn-mute" type="button">Mute</button>
      </div>
    </div>
    <div class="salas-row" id="salasRow"></div>
  </header>

  <div class="online-bar">
    <span>En línea:</span>
    <span id="onlineLista">Conectando...</span>
  </div>

  <div id="banner"></div>
  <div id="lista"></div>

  <div id="camModal">
    <div class="cam-card">
      <h3>Elegir modalidad</h3>
      <button id="optCamara" class="cam-opt" type="button">📸 Cámara (foto instantánea)</button>
      <button id="optGaleria" class="cam-opt" type="button">🖼️ Galería / archivo</button>
      <button id="optCancelar" class="cam-cancel" type="button">Cancelar</button>
    </div>
  </div>

  <div class="ttl-bar">
    <span>Autodestrucción fotos:</span>
    <select id="fotoTtl">
      <option value="0">Sin límite</option>
      <option value="10">10 seg</option>
      <option value="30" selected>30 seg</option>
      <option value="60">1 min</option>
      <option value="300">5 min</option>
    </select>
  </div>

  <form id="form">
    <button id="btnFoto" class="icon-btn" type="button" title="Foto o cámara">📷</button>
    <button id="btnMusica" class="icon-btn" type="button" title="Subir música">🎵</button>
    <input id="inputCamara" type="file" accept="image/*" capture="environment" hidden>
    <input id="inputGaleria" type="file" accept="image/*" hidden>
    <input id="inputMusica" type="file" accept="audio/*" hidden>
    <input id="texto" placeholder="Mensaje en ChatAnonymos..." autocomplete="off">
    <button id="btnEnviar" class="icon-btn" type="submit" title="Enviar">➤</button>
  </form>

  <audio id="notifAudio" preload="auto" src="/notif-sound"></audio>

  <script>
    const SALAS = {
      "ChatAnonymos": "#38bdf8",
      "Azul": "#3b82f6",
      "Verde": "#22c55e",
      "Rojo": "#f43f5e",
      "Morado": "#a855f7",
      "Amarillo": "#f59e0b",
      "Cian": "#06b6d4"
    };

    const clientId = localStorage.getItem("lan_cid") || (Math.random().toString(36).slice(2) + Date.now().toString(36));
    localStorage.setItem("lan_cid", clientId);

    const nombreEl = document.getElementById("nombre");
    const salasRow = document.getElementById("salasRow");
    const onlineLista = document.getElementById("onlineLista");
    const lista = document.getElementById("lista");
    const textoEl = document.getElementById("texto");
    const banner = document.getElementById("banner");
    const btnMute = document.getElementById("btnMute");
    const notifAudio = document.getElementById("notifAudio");
    const fotoTtlEl = document.getElementById("fotoTtl");
    const camModal = document.getElementById("camModal");
    const inputCamara = document.getElementById("inputCamara");
    const inputGaleria = document.getElementById("inputGaleria");
    const inputMusica = document.getElementById("inputMusica");

    nombreEl.value = localStorage.getItem("lan_nombre") || "Anon-" + clientId.slice(0, 3);
    let salaActual = localStorage.getItem("lan_sala") || "ChatAnonymos";
    if (!SALAS[salaActual]) salaActual = "ChatAnonymos";

    let muteado = localStorage.getItem("lan_mute") === "1";
    let ev = null;
    let audioCtx = null;
    let stopTimer = null;
    let maxIdOcultoLocal = 0;
    const nodosPorId = new Map();
    const timersExp = new Map();

    function keyCorteLocal() {
      return `lan_corte_${salaActual}`;
    }

    function cargarCorteLocal() {
      maxIdOcultoLocal = parseInt(localStorage.getItem(keyCorteLocal()) || "0", 10) || 0;
    }

    function actualizarBotonMute() {
      btnMute.textContent = muteado ? "Muted" : "Mute";
      btnMute.classList.toggle("muted", muteado);
      localStorage.setItem("lan_mute", muteado ? "1" : "0");
    }

    function aplicarTemaSala() {
      document.documentElement.style.setProperty("--acento", SALAS[salaActual]);
      textoEl.placeholder = `Mensaje en ${salaActual}...`;
      document.querySelectorAll(".sala-pill").forEach(b => {
        b.classList.toggle("activa", b.dataset.sala === salaActual);
      });
    }

    function pintarSalas() {
      salasRow.innerHTML = "";
      Object.entries(SALAS).forEach(([nombre, color]) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "sala-pill" + (nombre === salaActual ? " activa" : "");
        btn.dataset.sala = nombre;
        btn.innerHTML = `<span class="sala-dot" style="background:${color}"></span>${nombre}`;
        btn.onclick = () => cambiarSala(nombre);
        salasRow.appendChild(btn);
      });
      aplicarTemaSala();
    }

    function desbloquearAudio() {
      try {
        if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        if (audioCtx.state === "suspended") audioCtx.resume();
      } catch (_) {}
    }
    document.addEventListener("pointerdown", desbloquearAudio, { passive: true });

    function reproducirNotif() {
      if (muteado) return;
      try {
        if (stopTimer) clearTimeout(stopTimer);
        notifAudio.pause();
        notifAudio.currentTime = 0;
        const p = notifAudio.play();
        stopTimer = setTimeout(() => {
          notifAudio.pause();
          notifAudio.currentTime = 0;
        }, 1500);
        if (p && p.catch) p.catch(() => fallbackBeep());
      } catch (_) {
        fallbackBeep();
      }
    }

    function fallbackBeep() {
      if (muteado) return;
      try {
        desbloquearAudio();
        if (!audioCtx) return;
        const ahora = audioCtx.currentTime;
        const osc = audioCtx.createOscillator();
        const g = audioCtx.createGain();
        osc.frequency.setValueAtTime(660, ahora);
        osc.frequency.exponentialRampToValueAtTime(880, ahora + 0.08);
        g.gain.setValueAtTime(0.001, ahora);
        g.gain.exponentialRampToValueAtTime(0.14, ahora + 0.02);
        g.gain.exponentialRampToValueAtTime(0.001, ahora + 0.22);
        osc.connect(g); g.connect(audioCtx.destination);
        osc.start(ahora); osc.stop(ahora + 0.24);
      } catch (_) {}
    }

    function ejecutarZumbido(remitente) {
      banner.textContent = `¡ZUMBIDO de ${remitente}!`;
      banner.classList.add("ver");
      document.body.classList.remove("zumbando");
      void document.body.offsetWidth;
      document.body.classList.add("zumbando");
      if (navigator.vibrate) navigator.vibrate([220, 80, 220, 80, 320, 80, 220]);
      reproducirNotif();
      clearTimeout(ejecutarZumbido._t);
      ejecutarZumbido._t = setTimeout(() => banner.classList.remove("ver"), 3200);
    }

    function colorAvatar(nombre) {
      const cols = Object.values(SALAS);
      let h = 0;
      for (let i = 0; i < nombre.length; i++) h = (h * 31 + nombre.charCodeAt(i)) >>> 0;
      return cols[h % cols.length];
    }

    function eliminarNodoMensaje(id) {
      const row = nodosPorId.get(id);
      if (row) {
        row.remove();
        nodosPorId.delete(id);
      }
      if (timersExp.has(id)) {
        clearInterval(timersExp.get(id));
        timersExp.delete(id);
      }
    }

    async function borrarParaTodos(id) {
      await fetch("/borrar", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id, sala: salaActual, remitente: nombreEl.value.trim() || "Anon" })
      });
    }

    function renderMensaje(m, sonar) {
      if (m.id <= maxIdOcultoLocal) return;
      if (nodosPorId.has(m.id)) return;
      const miNombre = nombreEl.value.trim() || "Anon";
      const mio = m.remitente === miNombre;

      const row = document.createElement("div");
      row.className = "msg-row" + (mio ? " mio" : "");
      row.dataset.id = m.id;

      const av = document.createElement("div");
      av.className = "avatar";
      av.style.background = colorAvatar(m.remitente);
      av.textContent = m.remitente.slice(0, 2).toUpperCase();

      const burbuja = document.createElement("div");
      burbuja.className = "burbuja";

      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = `${m.remitente} · ${m.hora}`;
      burbuja.appendChild(meta);

      if (m.foto) {
        const img = document.createElement("img");
        img.className = "foto-img";
        img.src = m.foto;
        burbuja.appendChild(img);

        if (m.expira_en) {
          const badge = document.createElement("span");
          badge.className = "ttl-badge";
          burbuja.appendChild(badge);
          const actualizarTtl = () => {
            const rest = Math.max(0, Math.ceil(m.expira_en - Date.now() / 1000));
            badge.textContent = `⏳ ${rest}s`;
            if (rest <= 0) eliminarNodoMensaje(m.id);
          };
          actualizarTtl();
          timersExp.set(m.id, setInterval(actualizarTtl, 1000));
        }
      }

      if (m.musica) {
        const aw = document.createElement("div");
        aw.className = "audio-wrap";
        const au = document.createElement("audio");
        au.controls = true;
        au.preload = "metadata";
        au.src = m.musica;
        aw.appendChild(au);
        burbuja.appendChild(aw);
      }

      if (m.texto) {
        const c = document.createElement("div");
        c.className = "cuerpo";
        c.textContent = m.texto;
        burbuja.appendChild(c);
      }

      row.appendChild(av);
      row.appendChild(burbuja);

      if (mio) {
        const trash = document.createElement("button");
        trash.type = "button";
        trash.className = "trash-btn";
        trash.title = "Eliminar para todos";
        trash.textContent = "🗑️";
        trash.onclick = (e) => {
          e.stopPropagation();
          borrarParaTodos(m.id);
        };
        row.appendChild(trash);

        let pressTimer = null;
        const startPress = () => {
          pressTimer = setTimeout(() => {
            document.querySelectorAll(".msg-row.show-trash").forEach(el => {
              if (el !== row) el.classList.remove("show-trash");
            });
            row.classList.toggle("show-trash");
          }, 550);
        };
        const cancelPress = () => {
          if (pressTimer) clearTimeout(pressTimer);
        };
        row.addEventListener("pointerdown", startPress);
        row.addEventListener("pointerup", cancelPress);
        row.addEventListener("pointercancel", cancelPress);
        row.addEventListener("pointerleave", cancelPress);
      }

      nodosPorId.set(m.id, row);
      lista.appendChild(row);
      lista.scrollTop = lista.scrollHeight;

      if (sonar && !mio) {
        if (navigator.vibrate) navigator.vibrate([120, 60, 120]);
        reproducirNotif();
      }
    }

    function pintarOnline(usuarios) {
      const enSala = usuarios.filter(u => u.sala === salaActual);
      if (!enSala.length) {
        onlineLista.textContent = "Solo tú";
        return;
      }
      onlineLista.innerHTML = enSala.map(u => `<span class="user-chip">● ${u.nombre}</span>`).join(" ");
    }

    async function cargarHistorial() {
      cargarCorteLocal();
      lista.innerHTML = "";
      nodosPorId.clear();
      timersExp.forEach(t => clearInterval(t));
      timersExp.clear();
      const r = await fetch(`/mensajes?sala=${encodeURIComponent(salaActual)}`, { cache: "no-store" });
      if (!r.ok) return;
      const arr = await r.json();
      arr.forEach(m => renderMensaje(m, false));
    }

    function conectarSSE() {
      if (ev) ev.close();
      const n = encodeURIComponent(nombreEl.value.trim() || "Anon");
      const s = encodeURIComponent(salaActual);
      const id = encodeURIComponent(clientId);
      ev = new EventSource(`/events?id=${id}&nombre=${n}&sala=${s}`);
      ev.onmessage = (e) => {
        const data = JSON.parse(e.data);
        if (data.tipo === "online") {
          pintarOnline(data.usuarios || []);
        } else if (data.tipo === "zumbido") {
          ejecutarZumbido(data.remitente || "Alguien");
        } else if (data.tipo === "mensaje") {
          renderMensaje(data.data, true);
        } else if (data.tipo === "borrar_mensaje") {
          eliminarNodoMensaje(data.id);
        }
      };
    }

    function cambiarSala(nueva) {
      salaActual = nueva;
      localStorage.setItem("lan_sala", salaActual);
      aplicarTemaSala();
      cargarHistorial();
      conectarSSE();
    }

    nombreEl.onchange = () => {
      localStorage.setItem("lan_nombre", nombreEl.value.trim() || "Anon");
      conectarSSE();
    };

    btnMute.onclick = () => {
      desbloquearAudio();
      muteado = !muteado;
      actualizarBotonMute();
    };

    document.getElementById("btnZumbido").onclick = async () => {
      desbloquearAudio();
      await fetch("/zumbido", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({
          remitente: nombreEl.value.trim() || "Anon",
          sala: salaActual
        })
      });
    };

    // Limpiar SOLO la ventana del usuario que presiona el botón
    document.getElementById("btnLimpiar").onclick = () => {
      let maxId = maxIdOcultoLocal;
      nodosPorId.forEach((_, id) => { if (id > maxId) maxId = id; });
      maxIdOcultoLocal = maxId;
      localStorage.setItem(keyCorteLocal(), String(maxIdOcultoLocal));
      lista.innerHTML = "";
      nodosPorId.clear();
      timersExp.forEach(t => clearInterval(t));
      timersExp.clear();
    };

    // Selector de cámara o galería
    document.getElementById("btnFoto").onclick = () => camModal.classList.add("open");
    document.getElementById("optCancelar").onclick = () => camModal.classList.remove("open");
    document.getElementById("optCamara").onclick = () => {
      camModal.classList.remove("open");
      inputCamara.click();
    };
    document.getElementById("optGaleria").onclick = () => {
      camModal.classList.remove("open");
      inputGaleria.click();
    };
    document.getElementById("btnMusica").onclick = () => inputMusica.click();

    function leerArchivoDataURL(file) {
      return new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onload = () => resolve(fr.result);
        fr.onerror = reject;
        fr.readAsDataURL(file);
      });
    }

    async function manejarImagenInput(inputEl) {
      const file = inputEl.files && inputEl.files[0];
      if (!file) return;
      const dataUrl = await leerArchivoDataURL(file);
      const ttl = parseInt(fotoTtlEl.value || "0", 10);
      await fetch("/enviar", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          remitente: nombreEl.value.trim() || "Anon",
          sala: salaActual,
          texto: textoEl.value.trim(),
          foto: dataUrl,
          ttl_segundos: ttl
        })
      });
      textoEl.value = "";
      inputEl.value = "";
    }

    inputCamara.onchange = () => manejarImagenInput(inputCamara);
    inputGaleria.onchange = () => manejarImagenInput(inputGaleria);

    inputMusica.onchange = async () => {
      const file = inputMusica.files && inputMusica.files[0];
      if (!file) return;
      const dataUrl = await leerArchivoDataURL(file);
      await fetch("/enviar", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          remitente: nombreEl.value.trim() || "Anon",
          sala: salaActual,
          texto: file.name,
          musica: dataUrl,
          ttl_segundos: 0
        })
      });
      inputMusica.value = "";
    };

    document.getElementById("form").onsubmit = async (e) => {
      e.preventDefault();
      desbloquearAudio();
      const texto = textoEl.value.trim();
      if (!texto) return;
      textoEl.value = "";
      await fetch("/enviar", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          remitente: nombreEl.value.trim() || "Anon",
          sala: salaActual,
          texto,
          foto: "",
          musica: "",
          ttl_segundos: 0
        })
      });
    };

    setInterval(() => {
      fetch("/heartbeat", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({
          id: clientId,
          nombre: nombreEl.value.trim() || "Anon",
          sala: salaActual
        })
      }).catch(() => {});
    }, 4000);

    actualizarBotonMute();
    pintarSalas();
    cargarHistorial();
    conectarSSE();
  </script>
</body>
</html>
"""

class Manejador(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _enviar_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/chat"):
            raw = HTML_CHAT.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif parsed.path == "/notif-sound":
            if os.path.exists(ARCHIVO_SONIDO):
                ctype = mimetypes.guess_type(ARCHIVO_SONIDO)[0] or "audio/mpeg"
                with open(ARCHIVO_SONIDO, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.end_headers()
        elif parsed.path == "/mensajes":
            qs = urllib.parse.parse_qs(parsed.query)
            sala = qs.get("sala", ["ChatAnonymos"])[0]
            with LOCK:
                purgar_expirados_locked()
                filtrados = [m for m in MENSAJES if m.get("sala", "ChatAnonymos") == sala]
            self._enviar_json(filtrados[-120:])
        elif parsed.path == "/events":
            qs = urllib.parse.parse_qs(parsed.query)
            cid = qs.get("id", [str(time.time())])[0][:40]
            nombre = (qs.get("nombre", ["Anon"])[0] or "Anon").strip()[:25]
            sala = qs.get("sala", ["ChatAnonymos"])[0]
            if sala not in SALAS_COLORES:
                sala = "ChatAnonymos"

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            cliente = {"id": cid, "nombre": nombre, "sala": sala, "cola": [], "ultimo_visto": time.time()}
            with LOCK:
                CLIENTES.append(cliente)
            broadcast_online()

            try:
                while True:
                    chunks = []
                    with LOCK:
                        cliente["ultimo_visto"] = time.time()
                        if cliente["cola"]:
                            chunks = cliente["cola"][:]
                            cliente["cola"].clear()
                    if chunks:
                        for c in chunks:
                            self.wfile.write(c)
                        self.wfile.flush()
                    else:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        time.sleep(0.35)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                with LOCK:
                    if cliente in CLIENTES:
                        CLIENTES.remove(cliente)
                broadcast_online()
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        largo = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(largo).decode("utf-8", errors="replace")

        if self.path == "/heartbeat":
            datos = urllib.parse.parse_qs(raw)
            cid = datos.get("id", [""])[0]
            nombre = (datos.get("nombre", ["Anon"])[0] or "Anon").strip()[:25]
            sala = datos.get("sala", ["ChatAnonymos"])[0]
            with LOCK:
                for c in CLIENTES:
                    if c["id"] == cid:
                        c["nombre"] = nombre
                        c["sala"] = sala
                        c["ultimo_visto"] = time.time()
            self._enviar_json({"ok": True})
            return

        if self.path == "/zumbido":
            datos = urllib.parse.parse_qs(raw)
            remitente = (datos.get("remitente", ["Anon"])[0] or "Anon").strip()[:25]
            sala = datos.get("sala", ["ChatAnonymos"])[0]
            broadcast({"tipo": "zumbido", "remitente": remitente, "hora": time.strftime("%H:%M:%S")}, sala=sala)
            self._enviar_json({"ok": True})
            return

        if self.path == "/borrar":
            try:
                datos = json.loads(raw)
            except Exception:
                self._enviar_json({"ok": False}, 400)
                return
            mid = datos.get("id")
            sala = str(datos.get("sala", "ChatAnonymos"))
            with LOCK:
                MENSAJES[:] = [m for m in MENSAJES if m.get("id") != mid]
                guardar_historial_locked()
            broadcast({"tipo": "borrar_mensaje", "id": mid, "sala": sala}, sala=sala)
            self._enviar_json({"ok": True})
            return

        if self.path == "/enviar":
            try:
                datos = json.loads(raw)
            except Exception:
                self._enviar_json({"ok": False}, 400)
                return
            remitente = str(datos.get("remitente", "Anon")).strip()[:25] or "Anon"
            sala = str(datos.get("sala", "ChatAnonymos"))
            if sala not in SALAS_COLORES:
                sala = "ChatAnonymos"
            texto = str(datos.get("texto", "")).strip()
            foto = str(datos.get("foto", "")).strip()
            musica = str(datos.get("musica", "")).strip()
            ttl = int(datos.get("ttl_segundos", 0) or 0)

            if not texto and not foto and not musica:
                self._enviar_json({"ok": False}, 400)
                return

            ahora = time.time()
            expira_en = (ahora + ttl) if (foto and ttl > 0) else None

            with LOCK:
                nuevo_id = (MENSAJES[-1]["id"] + 1) if MENSAJES else 1
                msg = {
                    "id": nuevo_id,
                    "sala": sala,
                    "remitente": remitente,
                    "texto": texto,
                    "foto": foto if foto.startswith("data:image/") else "",
                    "musica": musica if musica.startswith("data:audio/") else "",
                    "expira_en": expira_en,
                    "hora": time.strftime("%H:%M"),
                }
                MENSAJES.append(msg)
                guardar_historial_locked()

            broadcast({"tipo": "mensaje", "data": msg}, sala=sala)
            self._enviar_json({"ok": True, "id": msg["id"]})
            return

        self.send_response(404)
        self.end_headers()

class ServidorHilos(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--puerto", type=int, default=PUERTO)
    parser.add_argument("--publico", action="store_true", help="Expone el chat por túnel temporal desde Termux")
    parser.add_argument("--tunel", choices=["auto", "cloudflared", "ssh"], default="auto")
    args = parser.parse_args()

    cargar_historial()
    threading.Thread(target=watcher_expiracion, daemon=True).start()

    ip = obtener_ip_local()
    print(f"ChatAnonymos LAN activo en: http://{ip}:{args.puerto}")
    print(f"Sonido notif: {'OK (' + ARCHIVO_SONIDO + ')' if os.path.exists(ARCHIVO_SONIDO) else 'Respaldo WebAudio'}")

    tunel_procs = []
    if args.publico:
        tunel_procs = iniciar_tunel(args.puerto, args.tunel)

    servidor = ServidorHilos(("0.0.0.0", args.puerto), Manejador)
    hilo_srv = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo_srv.start()

    try:
        for p in tunel_procs:
            if p.stdout:
                for line in p.stdout:
                    line = line.strip()
                    if line:
                        print(f"[TÚNEL] {line}")
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nCerrando servidor y túnel...")
    finally:
        servidor.shutdown()
        for p in tunel_procs:
            p.terminate()

if __name__ == "__main__":
    main()