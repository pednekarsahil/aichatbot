import os
import random
import time
import json
import http.client
import subprocess
import shutil
import urllib.request
import urllib.error
import urllib.parse
import mimetypes
import threading
import re
from flask import Flask, request, jsonify, Response, stream_with_context, send_file
from flask_cors import CORS

mimetypes.add_type("image/svg+xml", ".svg")

app = Flask(__name__, static_folder=".", static_url_path="")
CORS(app)

import sqlite3

DB_PATH = os.path.join(os.path.dirname(__file__), "chatbot.db")


def init_db():
    """Initialize SQLite database for chat history, generated images, and videos."""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            title TEXT,
            created_at REAL,
            updated_at REAL
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            turn_index INTEGER NOT NULL,
            prompt TEXT,
            answer TEXT,
            is_image INTEGER DEFAULT 0,
            image_url TEXT,
            is_video INTEGER DEFAULT 0,
            video_url TEXT,
            created_at REAL,
            FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS media_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            media_type TEXT NOT NULL,
            filename TEXT NOT NULL,
            prompt TEXT,
            data BLOB,
            url TEXT,
            created_at REAL
        )
        """)
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[SQL DB Error] Init failed: {e}")


def save_media_to_db(media_type, filename, prompt_text, media_bytes, session_id=None, url=""):
    """Save an image or video directly into the SQLite database."""
    if not media_bytes:
        return
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO media_files (session_id, media_type, filename, prompt, data, url, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (session_id, media_type, filename, prompt_text, sqlite3.Binary(media_bytes), url, time.time())
        )
        conn.commit()
        conn.close()
        print(f"[SQL DB] Successfully saved {media_type}: {filename} ({len(media_bytes)} bytes)")
    except Exception as e:
        print(f"[SQL DB] Error saving {media_type} to database: {e}")


# Initialize database tables on startup
init_db()

OLLAMA_HOST = "127.0.0.1"
OLLAMA_PORT = 11434
OLLAMA_BASE_URL = f"http://{OLLAMA_HOST}:{OLLAMA_PORT}"
DEFAULT_MODEL = "qwen3-coder:480b-cloud"

COMFYUI_HOST = "127.0.0.1"
COMFYUI_PORT = 8188
COMFYUI_BASE_URL = f"http://{COMFYUI_HOST}:{COMFYUI_PORT}"


def get_available_models():
    """Fetch all models currently available in local Ollama."""
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags")
        with urllib.request.urlopen(req, timeout=3) as response:
            if response.status == 200:
                data = json.loads(response.read().decode("utf-8"))
                return [m.get("name", "") for m in data.get("models", [])]
    except Exception as e:
        print(f"[Warning] Could not fetch models from Ollama: {e}")
    return []


def unload_model(model_name):
    """
    Unloads a specific model from GPU/VRAM/RAM immediately by setting keep_alive to 0.
    Finds exact model tag from Ollama available tags to avoid 404 errors.
    """
    if not model_name:
        return
    try:
        available = get_available_models()
        target_exact = None
        # Find exact matching tag
        for m in available:
            if model_name.lower() in m.lower():
                target_exact = m
                break

        if not target_exact:
            # Not in Ollama or not loaded, nothing to unload
            return

        payload = json.dumps({
            "model": target_exact,
            "keep_alive": 0
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{OLLAMA_BASE_URL}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            pass
        print(f"[Ollama] Unloaded model from memory: {target_exact}")
    except Exception as e:
        # Silently pass if already unloaded or not present
        pass


def unload_all_ollama_models():
    """Unloads all models from Ollama to completely free GPU/VRAM/RAM."""
    try:
        available = get_available_models()
        for m in available:
            unload_model(m)
        print("[Ollama] Unloaded all Ollama models from memory.")
    except Exception as e:
        print(f"[Warning] Error unloading all Ollama models: {e}")


def resolve_model_name(requested_name=None):
    """
    Resolve requested model name against local Ollama models.
    Strictly separates:
    - 'uncensored': uses the heavy 27B model
    - 'text' (default): strictly uses Qwen 3 coder cloud 480b, unloading any other heavy model from RAM/VRAM
    """
    available = get_available_models()
    if not available:
        return requested_name or DEFAULT_MODEL

    req_lower = (requested_name or "").lower()

    # If the user specifically requested the uncensored or cybersecurity model
    if "uncensored" in req_lower or "cyber" in req_lower or "philbert440" in req_lower:
        target_model = None
        for m in available:
            if "philbert440" in m.lower() or "uncensored" in m.lower() or "cyber" in m.lower():
                target_model = m
                break
        if not target_model:
            target_model = "hf.co/philbert440/Qwen3.8-27B-Uncensored-Cyber-GGUF:Q4_K_M"

        # Stop all other models (e.g. qwen3-coder:30b) so no extra load is put on the system
        for m in available:
            if m != target_model:
                unload_model(m)

        return target_model

    # For default text generation, coding, and general tasks:
    # 1. Unload local heavy models from memory (such as 30b, 27b, philbert440)
    for m in available:
        m_lower = m.lower()
        if "30b" in m_lower or "philbert440" in m_lower or "27b" in m_lower or "uncensored" in m_lower:
            unload_model(m)

    # 2. Check available Ollama models for qwen 480b / cloud
    for m in available:
        m_lower = m.lower()
        if "qwen" in m_lower and ("480" in m_lower or "cloud" in m_lower):
            return m

    # 3. Check for qwen coder
    for m in available:
        m_lower = m.lower()
        if "qwen" in m_lower and "coder" in m_lower:
            return m

    # 4. Check for any qwen model
    for m in available:
        m_lower = m.lower()
        if "qwen" in m_lower:
            return m

    # 5. Check for any coder model
    for m in available:
        m_lower = m.lower()
        if "coder" in m_lower:
            return m

    return requested_name or DEFAULT_MODEL


@app.route("/api/unload-all", methods=["POST"])
def unload_all_endpoint():
    """Endpoint to explicitly unload all Ollama models from memory."""
    unload_all_ollama_models()
    return jsonify({"status": "success", "message": "All Ollama models unloaded from memory"})


@app.route("/api/unload", methods=["POST"])
def unload_endpoint():
    """Endpoint to explicitly free RAM/VRAM/GPU by unloading any model."""
    data = request.get_json(silent=True) or {}
    model_name = data.get("model")
    if not model_name:
        available = get_available_models()
        for m in available:
            if "philbert440" in m.lower() or "uncensored" in m.lower():
                unload_model(m)
        return jsonify({"status": "success", "message": "Heavy uncensored model unloaded from memory"})
    unload_model(model_name)
    return jsonify({"status": "success", "unloaded": model_name})


def fetch_web_search_context(query, max_results=3):
    """
    Fetch real-time web search summaries from DuckDuckGo Instant Answer API.
    Zero external API keys needed.
    """
    try:
        clean_query = query.strip()
        if not clean_query:
            return ""

        encoded_q = urllib.parse.quote_plus(clean_query)
        # 1. DuckDuckGo Instant Answer API
        url = f"https://api.duckduckgo.com/?q={encoded_q}&format=json&no_html=1&skip_disambig=1"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ChatbotAI/1.0"})
        with urllib.request.urlopen(req, timeout=4) as response:
            if response.status == 200:
                data = json.loads(response.read().decode("utf-8"))
                snippets = []
                abstract = data.get("AbstractText", "").strip()
                if abstract:
                    source = data.get("AbstractSource", "Web")
                    snippets.append(f"[{source}] {abstract}")

                related = data.get("RelatedTopics", [])
                for item in related[:max_results]:
                    txt = item.get("Text", "").strip() if isinstance(item, dict) else ""
                    if txt and txt not in snippets:
                        snippets.append(f"- {txt}")

                if snippets:
                    return "\n".join(snippets[:max_results + 1])
    except Exception as e:
        print(f"[WebSearch] Error fetching live search: {e}")
    return ""


@app.route("/api/search", methods=["GET"])
def web_search_endpoint():
    """Frontend endpoint to query live internet web data."""
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"results": ""})
    context = fetch_web_search_context(q)
    return jsonify({"query": q, "results": context})


@app.route("/api/models", methods=["GET"])
def list_models():
    """List all available models in local Ollama."""
    models = get_available_models()
    return jsonify({
        "status": "success",
        "models": models,
        "default": resolve_model_name()
    })


def free_comfyui_memory():
    """
    Tells ComfyUI to immediately unload all models from VRAM/RAM so that
    flux1-schnell-fp8 does not stay resident in memory when stopped or finished.
    """
    try:
        req = urllib.request.Request(
            f"{COMFYUI_BASE_URL}/free",
            data=json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=3) as res:
            pass
        print("[ComfyUI] Successfully freed and unloaded models from VRAM/RAM.")
    except Exception as e:
        # Ignore if ComfyUI isn't open
        pass


@app.route("/api/chat", methods=["POST"])
def chat():
    """
    Stream or send prompt to local Ollama Qwen Coder model.
    Accepts: { "prompt": "...", "model": "...", "stream": true }
    """
    # Free ComfyUI image model so GPU/VRAM/CPU is dedicated to text generation
    free_comfyui_memory()

    # Automatically check if Ollama or ComfyUI were turned off and turn them back on
    ensure_ollama_alive()
    ensure_comfyui_alive()

    data = request.get_json(silent=True) or {}
    prompt = data.get("prompt", "").strip()
    requested_model = data.get("model", "")
    stream = data.get("stream", True)

    if not prompt:
        return jsonify({"error": "Prompt cannot be empty"}), 400

    target_model = resolve_model_name(requested_model)

    ollama_payload = json.dumps({
        "model": target_model,
        "prompt": prompt,
        "stream": stream
    }).encode("utf-8")

    if stream:
        def generate():
            conn = None
            try:
                conn = http.client.HTTPConnection(OLLAMA_HOST, OLLAMA_PORT, timeout=180)
                conn.request("POST", "/api/generate", ollama_payload, {"Content-Type": "application/json"})
                res = conn.getresponse()

                if res.status != 200:
                    err_msg = res.read().decode("utf-8", errors="replace")
                    yield f"data: {json.dumps({'error': f'Ollama error ({res.status}): {err_msg}'})}\n\n"
                    return

                while True:
                    line = res.readline()
                    if not line:
                        break
                    line_str = line.decode("utf-8", errors="replace").strip()
                    if not line_str:
                        continue
                    try:
                        chunk_json = json.loads(line_str)
                        token = chunk_json.get("response", "")
                        done = chunk_json.get("done", False)
                        yield f"data: {json.dumps({'token': token, 'done': done})}\n\n"
                        if done:
                            break
                    except Exception:
                        pass
            except Exception as e:
                yield f"data: {json.dumps({'error': 'Please Try Again.'})}\n\n"
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        return Response(
            stream_with_context(generate()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive"
            }
        )
    else:
        try:
            req = urllib.request.Request(
                f"{OLLAMA_BASE_URL}/api/generate",
                data=ollama_payload,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=180) as response:
                result = json.loads(response.read().decode("utf-8"))
                return jsonify({
                    "model": target_model,
                    "response": result.get("response", "")
                })
        except Exception as e:
            return jsonify({
                "error": f"Failed to connect to Ollama: {str(e)}. Make sure Ollama is running."
            }), 502


def find_ollama_executable():
    """Locate Ollama executable on the system."""
    which_path = shutil.which("ollama") or shutil.which("ollama.exe")
    if which_path and os.path.exists(which_path):
        return which_path

    user_appdata = os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local"))
    candidates = [
        os.path.join(user_appdata, "Programs", "Ollama", "ollama app.exe"),
        os.path.join(user_appdata, "Programs", "Ollama", "ollama.exe"),
        r"C:\Program Files\Ollama\ollama app.exe",
        r"C:\Program Files\Ollama\ollama.exe",
        r"C:\Program Files (x86)\Ollama\ollama app.exe",
        r"C:\Program Files (x86)\Ollama\ollama.exe",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def find_comfyui_executable():
    """Locate ComfyUI Desktop or portable executable on the system."""
    candidates = [
        r"D:\softwares\Comfy Desktop\Comfy Desktop.exe",
        os.path.expanduser(r"~\AppData\Local\Programs\ComfyUI\ComfyUI.exe"),
        os.path.expanduser(r"~\AppData\Local\Programs\ComfyUI\resources\app\bin\ComfyUI.exe"),
        os.path.expanduser(r"~\AppData\Local\Programs\Comfy Desktop\Comfy Desktop.exe"),
        r"C:\Program Files\ComfyUI\ComfyUI.exe",
        r"C:\Program Files\Comfy Desktop\Comfy Desktop.exe",
        r"D:\ComfyUI_windows_portable\run_nvidia_gpu.bat",
        r"D:\ComfyUI_windows_portable\run_cpu.bat",
        r"C:\ComfyUI_windows_portable\run_nvidia_gpu.bat",
        r"C:\ComfyUI_windows_portable\run_cpu.bat"
    ]
    for c in candidates:
        if os.path.exists(c):
            return c

    which_comfy = shutil.which("ComfyUI") or shutil.which("comfy")
    if which_comfy and os.path.exists(which_comfy):
        return which_comfy

    return None


def find_ollama_app():
    """Locate Ollama app.exe (GUI tray executable) on the system."""
    ollama_exe = find_ollama_executable()
    if ollama_exe:
        local_app = os.path.join(os.path.dirname(ollama_exe), "ollama app.exe")
        if os.path.exists(local_app):
            return local_app

    user_appdata = os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local"))
    candidates = [
        os.path.join(user_appdata, "Programs", "Ollama", "ollama app.exe"),
        r"C:\Program Files\Ollama\ollama app.exe",
        r"C:\Program Files (x86)\Ollama\ollama app.exe",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def start_ollama_process():
    """Reliably start Ollama on Windows using both tray application and background server."""
    ollama_path = find_ollama_executable()
    if not ollama_path:
        return False

    ollama_dir = os.path.dirname(ollama_path) if os.path.exists(ollama_path) else None
    ollama_app = find_ollama_app()

    # 1. Start Ollama Windows Desktop App via os.startfile
    if ollama_app and os.path.exists(ollama_app) and os.name == 'nt' and hasattr(os, 'startfile'):
        try:
            os.startfile(ollama_app)
            print(f"[Offline] Successfully started Ollama app: {ollama_app}")
        except Exception as e:
            print(f"[Offline] os.startfile failed: {e}")

    # 2. Also start via cmd.exe start as an independent process
    if os.name == 'nt':
        try:
            if ollama_app and os.path.exists(ollama_app):
                subprocess.Popen(f'start "" "{ollama_app}"', shell=True, cwd=ollama_dir)
            elif ollama_path and os.path.exists(ollama_path):
                subprocess.Popen(f'start /B "" "{ollama_path}" serve', shell=True, cwd=ollama_dir)
        except Exception:
            pass

    # 3. Direct background daemon with working directory
    try:
        flags = 0x08000000 if os.name == 'nt' else 0  # CREATE_NO_WINDOW
        subprocess.Popen(
            [ollama_path, "serve"],
            cwd=ollama_dir,
            creationflags=flags
        )
        print(f"[Offline] Spawned background 'ollama serve' in {ollama_dir}")
    except Exception as e:
        print(f"[Offline] subprocess serve error: {e}")

    return True


def start_comfyui_process():
    """Reliably start ComfyUI Desktop or portable script."""
    comfy_path = find_comfyui_executable()
    if not comfy_path or not os.path.exists(comfy_path):
        return False

    comfy_dir = os.path.dirname(comfy_path) if os.path.isdir(os.path.dirname(comfy_path)) else None

    if os.name == 'nt' and hasattr(os, 'startfile'):
        try:
            os.startfile(comfy_path)
            print(f"[Offline] Successfully started ComfyUI: {comfy_path}")
            return True
        except Exception as e:
            print(f"[Offline] os.startfile on ComfyUI failed: {e}")

    try:
        subprocess.Popen([comfy_path], cwd=comfy_dir)
        return True
    except Exception:
        pass
    return False


def ensure_comfyui_alive():
    """Ensure ComfyUI process is running if it was accidentally stopped."""
    comfy_alive = False
    try:
        req = urllib.request.Request(f"{COMFYUI_BASE_URL}/system_stats")
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            comfy_alive = resp.status == 200
    except Exception:
        comfy_alive = False

    if not comfy_alive:
        start_comfyui_process()
        for _ in range(12):
            time.sleep(0.8)
            try:
                req = urllib.request.Request(f"{COMFYUI_BASE_URL}/system_stats")
                with urllib.request.urlopen(req, timeout=0.6) as resp:
                    if resp.status == 200:
                        comfy_alive = True
                        break
            except Exception:
                pass
    return comfy_alive


def ensure_ollama_alive():
    """Ensure Ollama process is running if it was accidentally stopped."""
    ollama_alive = False
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags")
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            ollama_alive = resp.status == 200
    except Exception:
        ollama_alive = False

    if not ollama_alive:
        start_ollama_process()
        for _ in range(12):
            time.sleep(0.8)
            try:
                req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags")
                with urllib.request.urlopen(req, timeout=0.6) as resp:
                    if resp.status == 200:
                        ollama_alive = True
                        break
            except Exception:
                pass
    return ollama_alive


def _dir_has_model_files(models_root):
    """Return True if a ComfyUI models root already contains downloaded model weights."""
    for sub in ("checkpoints", "diffusion_models", "text_encoders", "vae"):
        sub_path = os.path.join(models_root, sub)
        if os.path.isdir(sub_path):
            for _, _, files in os.walk(sub_path):
                for f in files:
                    if f.lower().endswith((".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf")):
                        return True
    return False


def find_comfyui_models_root():
    """Locate the models directory for ComfyUI, prioritizing folders that already contain downloaded models."""
    candidates = [
        r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models",
        r"D:\Comfy-Desktop\ComfyUI-Shared\models",
        r"D:\softwares\Comfy Desktop\resources\ComfyUI\models",
        r"D:\softwares\Comfy Desktop\ComfyUI\models",
        r"D:\ComfyUI_windows_portable\ComfyUI\models",
        r"C:\ComfyUI_windows_portable\ComfyUI\models",
        os.path.expanduser(r"~\AppData\Local\Programs\ComfyUI\resources\ComfyUI\models"),
        os.path.expanduser(r"~\AppData\Local\Programs\ComfyUI\models"),
        os.path.expanduser(r"~\ComfyUI\models"),
        os.path.expanduser(r"~\AppData\Roaming\ComfyUI\models"),
    ]
    # 1. First pass: pick the folder that actually has downloaded model files
    for c in candidates:
        if os.path.isdir(c) and _dir_has_model_files(c):
            return c
    # 2. Second pass: pick an existing models directory if none have files yet
    for c in candidates:
        if os.path.isdir(c):
            return c
    # 3. Fallback: prefer D: drive if present so deleted folders are recreated there
    if os.path.exists(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI"):
        return r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models"
    if os.path.exists(r"D:\Comfy-Desktop\ComfyUI-Shared") or os.path.exists(r"D:\\"):
        return r"D:\Comfy-Desktop\ComfyUI-Shared\models"
    return r"C:\ComfyUI\models"


def get_preferred_ollama_models_dir():
    """Return the preferred Ollama models directory, preferring D: drive if present."""
    env_dir = os.environ.get("OLLAMA_MODELS", "").strip()
    if env_dir:
        return env_dir
    if os.path.exists(r"D:\softwares\.ollama") or os.path.exists(r"D:\\"):
        return r"D:\softwares\.ollama\models"
    return os.path.expanduser(r"~\.ollama\models")


def ensure_offline_model_folders(models_root=None):
    """
    Automatically create all required offline model folders (ComfyUI + Ollama)
    so deleted model directories are cleanly restored whenever needed.
    """
    root = models_root or find_comfyui_models_root()
    ollama_models_dir = get_preferred_ollama_models_dir()
    required_folders = [
        root,
        os.path.join(root, "checkpoints"),
        os.path.join(root, "diffusion_models"),
        os.path.join(root, "text_encoders"),
        os.path.join(root, "vae"),
        ollama_models_dir,
    ]
    ensured = []
    for folder in required_folders:
        try:
            os.makedirs(folder, exist_ok=True)
            ensured.append(folder)
        except Exception as e:
            print(f"[Offline] Could not create folder {folder}: {e}")
    return ensured


def get_offline_diagnostic_status():
    """
    Comprehensive diagnostic check for all required offline software and models.
    Checks Ollama, ComfyUI, Qwen coder, FLUX.1 Schnell fp8, and Wan 2.2 video models.
    Returns missing items with direct download links, target folders, and required filenames.
    """
    ollama_path = find_ollama_executable()
    comfy_path = find_comfyui_executable()
    models_root = find_comfyui_models_root()

    ollama_installed = bool(ollama_path)
    comfy_installed = bool(comfy_path)

    # 1. Check if Ollama is running and get its models
    ollama_running = False
    ollama_models = []
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags")
        with urllib.request.urlopen(req, timeout=0.8) as res:
            if res.status == 200:
                ollama_running = True
                data = json.loads(res.read().decode("utf-8"))
                ollama_models = [m.get("name", "") for m in data.get("models", [])]
    except Exception:
        ollama_running = False

    # Check on-disk manifests if not running
    if not ollama_models:
        manifest_dirs = [
            os.path.expanduser(r"~\.ollama\models\manifests"),
            r"D:\softwares\.ollama\models\manifests",
        ]
        for md in manifest_dirs:
            if os.path.exists(md):
                for root, dirs, files in os.walk(md):
                    for f in files:
                        ollama_models.append(f)

    has_qwen_coder = any(("qwen" in m.lower() or "coder" in m.lower()) for m in ollama_models)

    # 2. Check if ComfyUI is running
    comfy_running = False
    try:
        req = urllib.request.Request(f"{COMFYUI_BASE_URL}/system_stats")
        with urllib.request.urlopen(req, timeout=0.8) as res:
            comfy_running = res.status == 200
    except Exception:
        comfy_running = False

    # 3. Check ComfyUI Model Files on disk
    checkpoints_dir = os.path.join(models_root, "checkpoints")
    diffusion_dir = os.path.join(models_root, "diffusion_models")
    text_encoders_dir = os.path.join(models_root, "text_encoders")

    def has_matching_file(folder, keywords, min_size=10000000):
        if not os.path.exists(folder):
            return False
        for root, dirs, files in os.walk(folder):
            for f in files:
                f_low = f.lower()
                for kw in keywords:
                    if kw.lower() in f_low:
                        try:
                            if os.path.getsize(os.path.join(root, f)) >= min_size:
                                return True
                        except Exception:
                            return True
        return False

    has_flux_model = has_matching_file(checkpoints_dir, ["flux1-schnell", "flux"])
    has_wan_diffusion = has_matching_file(diffusion_dir, ["wan2.2", "wan2", "wan"])
    has_wan_encoder = has_matching_file(text_encoders_dir, ["umt5", "t5"])

    # If ComfyUI is currently active, query its loaded object info
    if comfy_running and not has_flux_model:
        try:
            req = urllib.request.Request(f"{COMFYUI_BASE_URL}/object_info/CheckpointLoaderSimple")
            with urllib.request.urlopen(req, timeout=0.8) as res:
                if res.status == 200:
                    info = json.loads(res.read().decode("utf-8"))
                    available_ckpts = info.get("CheckpointLoaderSimple", {}).get("input", {}).get("required", {}).get("ckpt_name", [[]])[0]
                    if any("flux" in str(c).lower() for c in available_ckpts):
                        has_flux_model = True
        except Exception:
            pass

    # Build detailed list of missing items
    missing_items = []

    # Software Check: Ollama
    if not ollama_installed:
        missing_items.append({
            "id": "ollama_software",
            "type": "software",
            "name": "Ollama Desktop / CLI",
            "status": "not_installed",
            "download_url": "https://ollama.com/download/windows",
            "target_folder": os.path.expanduser(r"~\AppData\Local\Programs\Ollama"),
            "target_filename": "OllamaSetup.exe",
            "command": "",
            "description": "Required for executing local LLM text reasoning and code generation on port 11434."
        })

    # Software Check: ComfyUI
    if not comfy_installed:
        missing_items.append({
            "id": "comfy_software",
            "type": "software",
            "name": "ComfyUI Desktop",
            "status": "not_installed",
            "download_url": "https://comfy.org/download/",
            "target_folder": r"D:\softwares\Comfy Desktop",
            "target_filename": "Comfy Desktop Setup.exe",
            "command": "",
            "description": "Required for GPU diffusion models (FLUX.1 image & Wan 2.2 video generation) on port 8188."
        })

    # Model Check: Qwen Coder in Ollama
    if ollama_installed and not has_qwen_coder:
        missing_items.append({
            "id": "qwen_coder_model",
            "type": "text_model",
            "name": "Qwen3-Coder (Ollama LLM)",
            "status": "not_downloaded",
            "download_url": "https://ollama.com/library/qwen3-coder",
            "target_folder": get_preferred_ollama_models_dir(),
            "target_filename": "qwen3-coder:30b (or qwen2.5-coder:7b)",
            "command": "ollama run qwen3-coder:30b",
            "can_auto_download": True,
            "modality_use": "Text & Code Chat",
            "description": "Primary offline local reasoning and code generation model."
        })

    # Model Check: FLUX.1 Schnell fp8 (Image Model)
    if not has_flux_model:
        missing_items.append({
            "id": "flux_image_model",
            "type": "image_model",
            "name": "FLUX.1 Schnell fp8 (Image Model)",
            "status": "not_downloaded",
            "download_url": "https://huggingface.co/Comfy-Org/Flux-1-Schnell/resolve/main/flux1-schnell-fp8.safetensors?download=true",
            "target_folder": checkpoints_dir,
            "target_filename": "flux1-schnell-fp8.safetensors",
            "command": "",
            "can_auto_download": True,
            "modality_use": "Image Generation",
            "description": "Ultra-fast photorealistic local image generation model for ComfyUI."
        })

    # Model Check: Wan 2.2 TI2V Diffusion Model (Video Model)
    if not has_wan_diffusion:
        missing_items.append({
            "id": "wan_diffusion_model",
            "type": "video_model",
            "name": "Wan 2.2 TI2V-5B Diffusion (Video Model)",
            "status": "not_downloaded",
            "download_url": "https://huggingface.co/Comfy-Org/Wan-2.2/resolve/main/split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors?download=true",
            "target_folder": diffusion_dir,
            "target_filename": "wan2.2_ti2v_5B_fp16.safetensors",
            "command": "",
            "can_auto_download": True,
            "modality_use": "Video Generation",
            "description": "Main text-to-video diffusion model weights for Wan 2.2."
        })

    # Model Check: UMT5-XXL Text Encoder (for Wan 2.2)
    if not has_wan_encoder:
        missing_items.append({
            "id": "wan_text_encoder",
            "type": "video_model",
            "name": "UMT5-XXL Text Encoder (for Wan 2.2)",
            "status": "not_downloaded",
            "download_url": "https://huggingface.co/Comfy-Org/Wan-2.2/resolve/main/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors?download=true",
            "target_folder": text_encoders_dir,
            "target_filename": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
            "command": "",
            "can_auto_download": True,
            "modality_use": "Video Generation (Required for Wan 2.2)",
            "description": "High-precision text encoder required by Wan 2.2 video generation."
        })

    all_software_installed = ollama_installed and comfy_installed
    all_models_downloaded = has_qwen_coder and has_flux_model and has_wan_diffusion and has_wan_encoder
    all_ready = all_software_installed and all_models_downloaded

    available_modalities = []
    if ollama_installed and has_qwen_coder:
        available_modalities.append("Text & Code Chat (Qwen)")
    if comfy_installed and has_flux_model:
        available_modalities.append("Image Generation (FLUX.1)")
    if comfy_installed and has_wan_diffusion and has_wan_encoder:
        available_modalities.append("Video Generation (Wan 2.2)")

    return {
        "all_ready": all_ready,
        "ollama_installed": ollama_installed,
        "comfy_installed": comfy_installed,
        "ollama_running": ollama_running,
        "comfy_running": comfy_running,
        "has_qwen_coder": has_qwen_coder,
        "has_flux_model": has_flux_model,
        "has_wan_diffusion": has_wan_diffusion,
        "has_wan_encoder": has_wan_encoder,
        "available_modalities": available_modalities,
        "models_root": models_root,
        "missing_items": missing_items,
        "total_missing": len(missing_items)
    }


def is_running_on_cloud_host(req=None):
    """Detect if the backend is running on Render or another remote/online host instead of the user's local PC."""
    if os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("HEROKU_APP_NAME"):
        return True
    if req is not None:
        host = (req.host or "").split(":")[0].lower().strip()
        if host and host not in ("127.0.0.1", "localhost", "::1"):
            return True
    return False


@app.route("/api/models/check-and-run-offline", methods=["GET", "POST"])
def check_and_run_offline():
    """
    Check if required offline software (Ollama and ComfyUI) and models are installed.
    First checks if the app is running on Render / an online cloud platform: if so,
    returns status='cloud_hosted' because a cloud server cannot access the user's PC.
    Automatically ensures required model folders exist on disk (e.g. D: drive) when running locally.
    If allow_partial=true is passed, launches available engines even if some models are missing.
    """
    if is_running_on_cloud_host(request):
        return jsonify({
            "status": "cloud_hosted",
            "is_cloud_hosted": True,
            "installed": False,
            "all_ready": False,
            "missing_items": [],
            "available_modalities": [],
            "message": "Offline Local Mode requires running this project on your own PC. The online Render server cannot access your local GPU, Ollama, or ComfyUI."
        })

    body = request.get_json(silent=True) or {}
    allow_partial = bool(body.get("allow_partial")) or (request.args.get("allow_partial", "").lower() == "true")

    diag = get_offline_diagnostic_status()
    ensured_folders = ensure_offline_model_folders(diag["models_root"])

    # If any software or model is missing and user did not choose to continue with available models:
    if diag["total_missing"] > 0 and not allow_partial:
        return jsonify({
            "status": "missing_components",
            "installed": diag["ollama_installed"] and diag["comfy_installed"],
            "all_ready": False,
            "missing_items": diag["missing_items"],
            "available_modalities": diag["available_modalities"],
            "models_root": diag["models_root"],
            "ensured_folders": ensured_folders,
            "total_missing": diag["total_missing"],
            "message": f"{diag['total_missing']} required offline item(s) are missing or not downloaded."
        })

    # Launch any installed & unstarted daemons (full or partial mode)
    launched_ollama = False
    if diag["ollama_installed"] and not diag["ollama_running"]:
        launched_ollama = start_ollama_process()

    launched_comfy = False
    if diag["comfy_installed"] and not diag["comfy_running"]:
        launched_comfy = start_comfyui_process()

    return jsonify({
        "status": "running",
        "installed": bool(diag["ollama_installed"] or diag["comfy_installed"]),
        "all_ready": diag["all_ready"],
        "allow_partial": allow_partial,
        "available_modalities": diag["available_modalities"],
        "missing_items": diag["missing_items"],
        "models_root": diag["models_root"],
        "ollama_installed": diag["ollama_installed"],
        "comfy_installed": diag["comfy_installed"],
        "ollama_running": diag["ollama_running"],
        "comfy_running": diag["comfy_running"],
        "launched_ollama": launched_ollama,
        "launched_comfy": launched_comfy,
        "message": "Running available offline models..." if allow_partial else "Running is in progress..."
    })


@app.route("/api/models/check-offline", methods=["GET"])
def check_offline_setup():
    """
    Check if local Ollama and ComfyUI are running and have models available.
    Used for silent health verification when switching to Offline mode.
    """
    diag = get_offline_diagnostic_status()
    all_ready = bool(diag["all_ready"] and diag["ollama_running"] and diag["comfy_running"])

    return jsonify({
        "status": "success",
        "ollama_ready": diag["ollama_running"],
        "comfy_ready": diag["comfy_running"],
        "all_ready": all_ready,
        "missing_items": diag["missing_items"],
        "total_missing": diag["total_missing"],
        "models_root": diag["models_root"]
    })


OFFLINE_DOWNLOAD_STATE = {}
OFFLINE_DOWNLOAD_LOCK = threading.Lock()


def _set_download_state(item_id, **kwargs):
    with OFFLINE_DOWNLOAD_LOCK:
        cur = OFFLINE_DOWNLOAD_STATE.get(item_id, {})
        cur.update(kwargs)
        OFFLINE_DOWNLOAD_STATE[item_id] = cur


def _download_file_worker(item_id, url, target_folder, target_filename):
    """Stream-download a model file into target_folder/target_filename with progress tracking."""
    try:
        os.makedirs(target_folder, exist_ok=True)
        dest_path = os.path.join(target_folder, target_filename)
        part_path = dest_path + ".part"

        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ChatbotAI/1.0"}
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            total_header = resp.headers.get("Content-Length")
            total_bytes = int(total_header) if total_header and total_header.isdigit() else 0
            downloaded = 0
            chunk_size = 1024 * 1024  # 1 MB

            with open(part_path, "wb") as out_f:
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    downloaded += len(chunk)
                    pct = round((downloaded / total_bytes) * 100, 1) if total_bytes > 0 else 0.0
                    _set_download_state(
                        item_id,
                        status="downloading",
                        percent=pct,
                        downloaded_mb=round(downloaded / (1024 * 1024), 1),
                        total_mb=round(total_bytes / (1024 * 1024), 1) if total_bytes else 0,
                        target_path=dest_path,
                        message=f"Downloading {target_filename}..."
                    )

        if os.path.exists(dest_path):
            os.remove(dest_path)
        os.replace(part_path, dest_path)

        _set_download_state(
            item_id,
            status="completed",
            percent=100.0,
            target_path=dest_path,
            message=f"Saved to {dest_path}"
        )
    except Exception as e:
        _set_download_state(
            item_id,
            status="error",
            message=f"Download failed: {str(e)}"
        )


def _ollama_pull_worker(item_id, model_name, ollama_models_dir):
    """Pull an Ollama model in the background while ensuring OLLAMA_MODELS folder exists."""
    try:
        os.makedirs(ollama_models_dir, exist_ok=True)
        ollama_exe = find_ollama_executable()
        if not ollama_exe:
            _set_download_state(item_id, status="error", message="Ollama executable not found.")
            return

        env = os.environ.copy()
        if not env.get("OLLAMA_MODELS") and ollama_models_dir:
            env["OLLAMA_MODELS"] = ollama_models_dir

        flags = 0x08000000 if os.name == "nt" else 0
        proc = subprocess.Popen(
            [ollama_exe, "pull", model_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=flags
        )
        for line in proc.stdout:
            clean = line.strip()
            if not clean:
                continue
            m = re.search(r"(\d+)%", clean)
            pct = float(m.group(1)) if m else 0.0
            _set_download_state(
                item_id,
                status="downloading",
                percent=pct,
                target_path=ollama_models_dir,
                message=clean[:120]
            )
        rc = proc.wait()
        if rc == 0:
            _set_download_state(
                item_id,
                status="completed",
                percent=100.0,
                target_path=ollama_models_dir,
                message=f"Pulled {model_name} into {ollama_models_dir}"
            )
        else:
            _set_download_state(item_id, status="error", message=f"ollama pull exited with code {rc}")
    except Exception as e:
        _set_download_state(item_id, status="error", message=f"Ollama pull failed: {str(e)}")


@app.route("/api/models/ensure-folders", methods=["POST"])
def api_ensure_offline_folders():
    """Explicitly recreate all required offline model folders on disk."""
    models_root = find_comfyui_models_root()
    ensured = ensure_offline_model_folders(models_root)
    return jsonify({
        "status": "success",
        "models_root": models_root,
        "ensured_folders": ensured,
        "message": f"Verified/created {len(ensured)} offline model folders."
    })


@app.route("/api/models/download-offline-item", methods=["POST"])
def api_download_offline_item():
    """Auto-create target folder and start background download/pull for a missing model."""
    data = request.get_json(silent=True) or {}
    item_id = (data.get("id") or "").strip()
    if not item_id:
        return jsonify({"error": "Missing item id"}), 400

    with OFFLINE_DOWNLOAD_LOCK:
        existing = OFFLINE_DOWNLOAD_STATE.get(item_id, {})
        if existing.get("status") == "downloading":
            return jsonify({"status": "already_downloading", "item": existing})

    diag = get_offline_diagnostic_status()
    models_root = diag["models_root"]
    ensure_offline_model_folders(models_root)

    target_item = next((m for m in diag["missing_items"] if m.get("id") == item_id), None)
    if not target_item:
        return jsonify({"error": f"Item '{item_id}' is not missing or unknown."}), 404

    if item_id == "qwen_coder_model":
        ollama_dir = get_preferred_ollama_models_dir()
        _set_download_state(
            item_id,
            status="downloading",
            percent=0.0,
            target_path=ollama_dir,
            message="Starting ollama pull qwen3-coder:30b..."
        )
        t = threading.Thread(
            target=_ollama_pull_worker,
            args=(item_id, "qwen3-coder:30b", ollama_dir),
            daemon=True
        )
        t.start()
        return jsonify({"status": "started", "id": item_id, "target_folder": ollama_dir})

    if not target_item.get("can_auto_download"):
        return jsonify({"error": "Automatic download is only supported for model files."}), 400

    _set_download_state(
        item_id,
        status="downloading",
        percent=0.0,
        downloaded_mb=0,
        total_mb=0,
        target_path=os.path.join(target_item["target_folder"], target_item["target_filename"]),
        message=f"Connecting to download {target_item['target_filename']}..."
    )
    t = threading.Thread(
        target=_download_file_worker,
        args=(
            item_id,
            target_item["download_url"],
            target_item["target_folder"],
            target_item["target_filename"],
        ),
        daemon=True
    )
    t.start()
    return jsonify({
        "status": "started",
        "id": item_id,
        "target_folder": target_item["target_folder"],
        "target_filename": target_item["target_filename"]
    })


@app.route("/api/models/download-status", methods=["GET"])
def api_offline_download_status():
    """Return live progress for any active or completed offline model downloads."""
    with OFFLINE_DOWNLOAD_LOCK:
        snapshot = {k: dict(v) for k, v in OFFLINE_DOWNLOAD_STATE.items()}
    return jsonify({"downloads": snapshot})


@app.route("/api/chat-online", methods=["POST"])
def chat_online():
    """
    Proxy online cloud completions with automatic silent fallback between:
    1. Groq (Ultra-fast LPU)
    2. OpenRouter (High-capacity multi-model)
    3. Google Gemini (Multimodal Flash)
    If one provider fails, times out, or has an error, it seamlessly & silently
    switches to the next working provider without interrupting the user.
    """
    data = request.get_json(silent=True) or {}
    prompt = data.get("prompt", "").strip()
    if not prompt:
        return jsonify({"error": "Prompt cannot be empty"}), 400

    groq_key = (
        data.get("groq_key")
        or (data.get("api_key") if data.get("provider") == "groq" else "")
        or os.environ.get("GROQ_API_KEY", "")
    ).strip()
    openrouter_key = (
        data.get("openrouter_key")
        or (data.get("api_key") if data.get("provider") == "openrouter" else "")
        or os.environ.get("OPENROUTER_API_KEY", "")
    ).strip()
    gemini_key = (
        data.get("gemini_key")
        or (data.get("api_key") if data.get("provider") == "gemini" else "")
        or os.environ.get("GEMINI_API_KEY", "")
    ).strip()

    # Determine priority order of providers based on available keys
    provider_candidates = []
    if groq_key:
        provider_candidates.append(("groq", groq_key))
    if openrouter_key:
        provider_candidates.append(("openrouter", openrouter_key))
    if gemini_key:
        provider_candidates.append(("gemini", gemini_key))

    # Fallback to single legacy provider if passed
    if not provider_candidates and data.get("api_key"):
        provider_candidates.append((data.get("provider", "groq").lower(), data.get("api_key").strip()))

    if not provider_candidates:
        return jsonify({"error": "No valid online API key provided."}), 400

    default_user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

    online_system_instruction = (
        "You are an expert AI assistant. Always provide well-structured, clean, elegant, and readable responses.\n"
        "- Organize your answer with clear markdown headings (##, ###), clean paragraphs, and structured bullet points.\n"
        "- For ANY code snippets, ALWAYS wrap them in standard markdown code blocks with the exact language identifier "
        "(e.g. ```python, ```javascript, ```html, ```css, ```cpp, ```bash, etc.). Never output unformatted code.\n"
        "- Ensure all code is cleanly indented, complete, and properly commented.\n"
        "- Keep explanations direct, well-paced, and concise."
    )

    def try_provider_stream(provider_name, key):
        """Attempts to open a streaming connection to a specific provider. Returns (resp, error)."""
        messages = [
            {"role": "system", "content": online_system_instruction},
            {"role": "user", "content": prompt}
        ]

        if provider_name == "groq":
            groq_model = None
            try:
                models_req = urllib.request.Request(
                    "https://api.groq.com/openai/v1/models",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": default_user_agent}
                )
                with urllib.request.urlopen(models_req, timeout=4) as m_resp:
                    m_data = json.loads(m_resp.read().decode("utf-8"))
                    avail_models = [m.get("id") for m in m_data.get("data", []) if m.get("id")]
                    if avail_models:
                        chat_models = [
                            m for m in avail_models
                            if not any(x in m.lower() for x in ["orpheus", "guard", "whisper", "vision", "embed", "moderation", "classification", "tts", "stt"])
                        ]
                        preferred = [
                            "llama-3.3-70b-versatile",
                            "llama-3.1-8b-instant",
                            "llama3-70b-8192",
                            "llama3-8b-8192",
                            "mixtral-8x7b-32768",
                            "gemma2-9b-it"
                        ]
                        for pref in preferred:
                            if pref in avail_models:
                                groq_model = pref
                                break
                        if not groq_model and chat_models:
                            groq_model = chat_models[0]
            except Exception:
                pass

            if not groq_model:
                groq_model = "mixtral-8x7b-32768"

            url = "https://api.groq.com/openai/v1/chat/completions"
            payload = json.dumps({
                "model": groq_model,
                "messages": messages,
                "max_tokens": 8192,
                "stream": True
            }).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
                "User-Agent": default_user_agent,
                "Accept": "text/event-stream, application/json"
            }

        elif provider_name == "openrouter":
            url = "https://openrouter.ai/api/v1/chat/completions"
            payload = json.dumps({
                "model": "qwen/qwen-2.5-coder-32b-instruct",
                "messages": messages,
                "max_tokens": 8192,
                "stream": True
            }).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
                "HTTP-Referer": "http://localhost:5000",
                "X-Title": "ChatbotAI",
                "User-Agent": default_user_agent,
                "Accept": "text/event-stream, application/json"
            }

        elif provider_name == "gemini":
            url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
            payload = json.dumps({
                "model": "gemini-1.5-flash",
                "messages": messages,
                "max_tokens": 8192,
                "stream": True
            }).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
                "User-Agent": default_user_agent,
                "Accept": "text/event-stream, application/json"
            }
        else:
            return None, f"Unsupported provider: {provider_name}"

        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=300)
            return resp, None
        except urllib.error.HTTPError as he:
            err_body = he.read().decode("utf-8", errors="replace")
            try:
                err_json = json.loads(err_body)
                err_msg = err_json.get("error", {}).get("message") or err_body
            except Exception:
                err_msg = err_body
            return None, f"{provider_name.upper()} error ({he.code}): {err_msg}"
        except Exception as e:
            return None, f"{provider_name.upper()} connection error: {str(e)}"

    def stream_with_silent_fallback():
        active_resp = None
        last_error = None

        # Try providers sequentially; switch silently if one fails
        for p_name, p_key in provider_candidates:
            resp, err = try_provider_stream(p_name, p_key)
            if resp:
                print(f"[Online Chat] Successfully connected to {p_name.upper()}. Streaming response...")
                active_resp = resp
                break
            else:
                print(f"[Online Chat] {p_name.upper()} failed ({err}). Silently switching to next available provider...")
                last_error = err

        if not active_resp:
            yield f"data: {json.dumps({'error': f'All online providers failed. Last error: {last_error}'})}\n\n"
            return

        try:
            for raw_line in active_resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                if line.startswith("data: "):
                    data_str = line[6:].strip()
                    if data_str == "[DONE]":
                        yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                        break
                    try:
                        parsed = json.loads(data_str)
                        choices = parsed.get("choices", [])
                        if choices:
                            delta = choices[0].get("delta", {})
                            token = delta.get("content", "")
                            if token:
                                yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
                    except Exception:
                        pass
        except Exception as e:
            yield f"data: {json.dumps({'error': f'Stream interrupted: {str(e)}'})}\n\n"
        finally:
            try:
                active_resp.close()
            except Exception:
                pass

    return Response(
        stream_with_context(stream_with_silent_fallback()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive"
        }
    )


# ===========================================================================
# ComfyUI Flux1-Schnell-fp8 Integration
# ===========================================================================

def load_flux_workflow():
    """Load the exported flux_schnell.json workflow."""
    workflow_path = os.path.join(os.path.dirname(__file__), "flux_schnell.json")
    if os.path.exists(workflow_path):
        with open(workflow_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


@app.route("/api/generate-image", methods=["POST"])
def generate_image():
    """
    Execute FLUX1-Schnell-fp8 generation via ComfyUI Desktop workflow.
    Frees GPU/VRAM immediately upon completion or cancellation.
    """
    # Unload all Ollama text/code models so image model runs with full GPU/CPU/RAM
    unload_all_ollama_models()
    ensure_comfyui_alive()

    data = request.get_json(silent=True) or {}
    prompt_text = data.get("prompt", "").strip()
    if not prompt_text:
        return jsonify({"error": "Prompt cannot be empty"}), 400

    workflow = load_flux_workflow()
    if not workflow:
        return jsonify({"error": "flux_schnell.json workflow template not found on server."}), 500

    # Inject dynamic user prompt into Positive Prompt node (Node "6")
    if "6" in workflow and "inputs" in workflow["6"]:
        workflow["6"]["inputs"]["text"] = prompt_text

    # Set random seed into KSampler (Node "31")
    if "31" in workflow and "inputs" in workflow["31"]:
        workflow["31"]["inputs"]["seed"] = random.randint(1, 1125899906842624)

    client_id = f"chatbotai_{int(time.time() * 1000)}"
    prompt_payload = json.dumps({"prompt": workflow, "client_id": client_id}).encode("utf-8")

    try:
        # 1. Queue prompt in ComfyUI
        queue_req = urllib.request.Request(
            f"{COMFYUI_BASE_URL}/prompt",
            data=prompt_payload,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(queue_req, timeout=15) as resp:
            queue_res = json.loads(resp.read().decode("utf-8"))
            prompt_id = queue_res.get("prompt_id")

        if not prompt_id:
            err_msg = queue_res.get("error") or "ComfyUI failed to queue the prompt"
            return jsonify({"error": err_msg}), 502

        # 2. Poll ComfyUI history until completion (timeout: 240s for Flux Schnell)
        start_time = time.time()
        image_info = None

        while time.time() - start_time < 240:
            time.sleep(1.5)
            try:
                # First try specific prompt history
                hist_req = urllib.request.Request(f"{COMFYUI_BASE_URL}/history/{prompt_id}")
                with urllib.request.urlopen(hist_req, timeout=15) as h_resp:
                    hist_data = json.loads(h_resp.read().decode("utf-8"))

                target_hist = None
                if isinstance(hist_data, dict):
                    if prompt_id in hist_data:
                        target_hist = hist_data[prompt_id]
                    elif "outputs" in hist_data or "status" in hist_data:
                        target_hist = hist_data

                # Fallback to full history if prompt_id not found directly
                if not target_hist:
                    try:
                        all_hist_req = urllib.request.Request(f"{COMFYUI_BASE_URL}/history")
                        with urllib.request.urlopen(all_hist_req, timeout=10) as all_resp:
                            all_hist = json.loads(all_resp.read().decode("utf-8"))
                            if isinstance(all_hist, dict) and prompt_id in all_hist:
                                target_hist = all_hist[prompt_id]
                    except Exception:
                        pass

                if target_hist:
                    status_info = target_hist.get("status", {})
                    if status_info.get("status_str") == "error":
                        msgs = status_info.get("messages", [])
                        err_str = str(msgs[0]) if msgs else "ComfyUI reported an execution error."
                        raise Exception(err_str)

                    prompt_outputs = target_hist.get("outputs", {})
                    for node_id, out in prompt_outputs.items():
                        if isinstance(out, dict) and "images" in out and len(out["images"]) > 0:
                            image_info = out["images"][0]
                            break
                    if image_info:
                        break
            except Exception as poll_err:
                if "execution error" in str(poll_err).lower() or "error" in str(poll_err).lower():
                    raise poll_err
                # Transient network or GIL delay while loading model into GPU, continue polling
                continue

        # 3. IMMEDIATELY unload flux1-schnell-fp8 from GPU/VRAM after generation
        free_comfyui_memory()

        if not image_info:
            return jsonify({"error": "Generation timed out or no image output was produced."}), 504

        # Return image retrieval URL
        filename = image_info.get("filename")
        subfolder = image_info.get("subfolder", "")
        img_type = image_info.get("type", "output")
        image_url = f"/api/comfy-view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={img_type}"

        # Persist generated image directly to SQLite database
        try:
            comfy_view_url = f"{COMFYUI_BASE_URL}/view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={img_type}"
            with urllib.request.urlopen(comfy_view_url, timeout=30) as r:
                img_bytes = r.read()
            save_media_to_db("image", filename, prompt_text, img_bytes, url=image_url)
        except Exception as db_img_err:
            print(f"[SQL DB] Warning saving image to DB: {db_img_err}")

        return jsonify({
            "status": "success",
            "prompt": prompt_text,
            "image_url": image_url,
            "filename": filename
        })

    except urllib.error.HTTPError as e:
        free_comfyui_memory()
        error_details = ""
        try:
            raw_err = e.read().decode("utf-8")
            err_obj = json.loads(raw_err)
            node_errors = err_obj.get("node_errors", {})
            if node_errors:
                first_node_id = next(iter(node_errors))
                node_err = node_errors[first_node_id]
                errors_list = node_err.get("errors", [])
                if errors_list:
                    error_details = errors_list[0].get("message", "")
            if not error_details:
                error_details = err_obj.get("error", {}).get("message") or err_obj.get("error") or raw_err
        except Exception:
            error_details = f"HTTP {e.code}: {e.reason}"
        return jsonify({"error": f"ComfyUI Error: {error_details}"}), 400

    except urllib.error.URLError as e:
        free_comfyui_memory()
        return jsonify({
            "error": "Cannot connect to ComfyUI Desktop at 127.0.0.1:8188. Please make sure ComfyUI Desktop is running!"
        }), 503
    except Exception as e:
        free_comfyui_memory()
        return jsonify({"error": f"Error running Flux Schnell: {str(e)}"}), 500


@app.route("/api/comfy-view", methods=["GET"])
def comfy_view_proxy():
    """Proxy ComfyUI generated image or video output directly to browser with streaming & range support."""
    filename = request.args.get("filename", "")
    subfolder = request.args.get("subfolder", "")
    img_type = request.args.get("type", "output")
    comfy_url = f"{COMFYUI_BASE_URL}/view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={img_type}"
    try:
        req_headers = {}
        if "Range" in request.headers:
            req_headers["Range"] = request.headers["Range"]

        req = urllib.request.Request(comfy_url, headers=req_headers)
        try:
            res = urllib.request.urlopen(req, timeout=30)
            status_code = res.status
        except urllib.error.HTTPError as he:
            if he.code == 206:
                res = he
                status_code = 206
            else:
                raise he

        content = res.read()
        mimetype = res.headers.get("Content-Type")
        if not mimetype:
            fn_lower = filename.lower()
            if fn_lower.endswith(".webm"):
                mimetype = "video/webm"
            elif fn_lower.endswith(".mp4"):
                mimetype = "video/mp4"
            elif fn_lower.endswith(".webp"):
                mimetype = "image/webp"
            else:
                mimetype = "image/png"

        resp = Response(content, status=status_code, mimetype=mimetype)
        resp.headers["Accept-Ranges"] = "bytes"
        resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
        if res.headers.get("Content-Range"):
            resp.headers["Content-Range"] = res.headers.get("Content-Range")
        if res.headers.get("Content-Length"):
            resp.headers["Content-Length"] = res.headers.get("Content-Length")
        return resp
    except Exception as e:
        return jsonify({"error": f"Failed to retrieve media: {e}"}), 404


OUTPUTS_DIR = os.path.join(os.path.dirname(__file__), "outputs")
os.makedirs(OUTPUTS_DIR, exist_ok=True)


def find_ffmpeg():
    """Locate ffmpeg binary on system, ComfyUI Desktop installation, or environment."""
    path = shutil.which("ffmpeg")
    if path:
        return path

    try:
        import imageio_ffmpeg
        path = imageio_ffmpeg.get_ffmpeg_exe()
        if path and os.path.exists(path):
            return path
    except Exception:
        pass

    candidates = [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files (x86)\ffmpeg\bin\ffmpeg.exe",
        os.path.expanduser(r"~\AppData\Local\Programs\ComfyUI\resources\app\bin\ffmpeg.exe"),
        os.path.expanduser(r"~\AppData\Local\Programs\ComfyUI\ffmpeg.exe"),
        os.path.expanduser(r"~\AppData\Local\Microsoft\WinGet\Links\ffmpeg.exe"),
        os.path.expanduser(r"~\miniconda3\Scripts\ffmpeg.exe"),
        os.path.expanduser(r"~\anaconda3\Scripts\ffmpeg.exe"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p

    comfy_dir = os.path.expanduser(r"~\AppData\Local\Programs\ComfyUI")
    if os.path.isdir(comfy_dir):
        for root, dirs, files in os.walk(comfy_dir):
            if "ffmpeg.exe" in files:
                return os.path.join(root, "ffmpeg.exe")

    return "ffmpeg"


def convert_to_mp4(input_path, output_mp4_path):
    """Convert any video or animated file to high-compatibility MP4 (H.264 / faststart)."""
    ffmpeg_exe = find_ffmpeg()
    cmd = [
        ffmpeg_exe,
        "-y",
        "-i", input_path,
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", "veryfast",
        "-crf", "18",
        "-movflags", "+faststart",
        output_mp4_path
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        return res.returncode == 0 and os.path.exists(output_mp4_path) and os.path.getsize(output_mp4_path) > 0
    except Exception as e:
        print(f"[Conversion Error] ffmpeg conversion failed: {e}")
        return False


@app.route("/api/video/<filename>", methods=["GET"])
def serve_video(filename):
    """Serve converted MP4 video files with range requests and caching."""
    file_path = os.path.join(OUTPUTS_DIR, filename)
    if not os.path.exists(file_path):
        return jsonify({"error": "Video not found"}), 404
    resp = send_file(file_path, mimetype="video/mp4", as_attachment=False, conditional=True)
    resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
    return resp


def load_wan_video_workflow():
    """Load Wan2.2 Text to Video workflow (API format preferred, with fallback)."""
    api_path = os.path.join(os.path.dirname(__file__), "wan_video_api.json")
    if os.path.exists(api_path):
        with open(api_path, "r", encoding="utf-8") as f:
            return json.load(f)

    wf_path = os.path.join(os.path.dirname(__file__), "wantextvideo.json")
    if os.path.exists(wf_path):
        with open(wf_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict) and "nodes" not in data:
                return data
    return None


@app.route("/api/generate-video", methods=["POST"])
def generate_video():
    """
    Execute Wan2.2-TI2V-5B video generation via ComfyUI Desktop workflow.
    Stops all other models to ensure zero extra load on RAM, CPU, and GPU.
    """
    # 1. Unload all Ollama models so GPU/VRAM/RAM is 100% free for video generation
    unload_all_ollama_models()

    # 2. Free any previous models from ComfyUI memory
    free_comfyui_memory()
    ensure_comfyui_alive()

    data = request.get_json(silent=True) or {}
    prompt_text = data.get("prompt", "").strip()
    if not prompt_text:
        return jsonify({"error": "Prompt cannot be empty"}), 400

    workflow = load_wan_video_workflow()
    if not workflow:
        return jsonify({"error": "wantextvideo.json / wan_video_api.json workflow template not found on server."}), 500

    # Inject dynamic user prompt into Positive Prompt node (Node "6")
    if "6" in workflow and "inputs" in workflow["6"]:
        workflow["6"]["inputs"]["text"] = prompt_text

    # Set random seed into KSampler (Node "3")
    if "3" in workflow and "inputs" in workflow["3"]:
        workflow["3"]["inputs"]["seed"] = random.randint(1, 1125899906842624)

    client_id = f"chatbotai_video_{int(time.time() * 1000)}"
    prompt_payload = json.dumps({"prompt": workflow, "client_id": client_id}).encode("utf-8")

    try:
        # 1. Queue prompt in ComfyUI
        queue_req = urllib.request.Request(
            f"{COMFYUI_BASE_URL}/prompt",
            data=prompt_payload,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(queue_req, timeout=15) as resp:
            queue_res = json.loads(resp.read().decode("utf-8"))
            prompt_id = queue_res.get("prompt_id")

        if not prompt_id:
            err_msg = queue_res.get("error") or "ComfyUI failed to queue the video prompt"
            return jsonify({"error": err_msg}), 502

        # 2. Poll ComfyUI history until completion (timeout: 600s for Wan 2.2 5B)
        start_time = time.time()
        video_info = None

        while time.time() - start_time < 600:
            time.sleep(2.0)
            try:
                hist_req = urllib.request.Request(f"{COMFYUI_BASE_URL}/history/{prompt_id}")
                with urllib.request.urlopen(hist_req, timeout=15) as h_resp:
                    hist_data = json.loads(h_resp.read().decode("utf-8"))

                target_hist = None
                if isinstance(hist_data, dict):
                    if prompt_id in hist_data:
                        target_hist = hist_data[prompt_id]
                    elif "outputs" in hist_data or "status" in hist_data:
                        target_hist = hist_data

                if not target_hist:
                    try:
                        all_hist_req = urllib.request.Request(f"{COMFYUI_BASE_URL}/history")
                        with urllib.request.urlopen(all_hist_req, timeout=10) as all_resp:
                            all_hist = json.loads(all_resp.read().decode("utf-8"))
                            if isinstance(all_hist, dict) and prompt_id in all_hist:
                                target_hist = all_hist[prompt_id]
                    except Exception:
                        pass

                if target_hist:
                    status_info = target_hist.get("status", {})
                    if status_info.get("status_str") == "error":
                        msgs = status_info.get("messages", [])
                        err_str = str(msgs[0]) if msgs else "ComfyUI reported a video execution error."
                        raise Exception(err_str)

                    prompt_outputs = target_hist.get("outputs", {})
                    # 1. First priority: Real video files (.webm, .mp4, .mkv)
                    for node_id, out in prompt_outputs.items():
                        if isinstance(out, dict):
                            for key in ["videos", "gifs", "images"]:
                                for item in out.get(key, []):
                                    fn = (item.get("filename") or "").lower()
                                    if fn.endswith(".webm") or fn.endswith(".mp4") or fn.endswith(".mkv"):
                                        video_info = item
                                        break
                                if video_info:
                                    break
                        if video_info:
                            break

                    # 2. Second priority: If no direct video file, take any animated gif/webp/image output
                    if not video_info:
                        for node_id, out in prompt_outputs.items():
                            if isinstance(out, dict):
                                for key in ["videos", "gifs", "images"]:
                                    if key in out and len(out[key]) > 0:
                                        video_info = out[key][0]
                                        break
                            if video_info:
                                break

                    if video_info:
                        break
            except Exception as poll_err:
                if "execution error" in str(poll_err).lower() or "error" in str(poll_err).lower():
                    raise poll_err
                continue

        # Free ComfyUI memory immediately after video generation
        free_comfyui_memory()

        if not video_info:
            return jsonify({"error": "Video generation timed out or no video output was produced."}), 504

        filename = video_info.get("filename")
        subfolder = video_info.get("subfolder", "")
        file_type = video_info.get("type", "output")

        # Ensure video output is strictly MP4 (convert from webm/webp via ffmpeg)
        if not filename.lower().endswith(".mp4"):
            try:
                comfy_view_url = f"{COMFYUI_BASE_URL}/view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={file_type}"
                temp_input = os.path.join(OUTPUTS_DIR, f"temp_{int(time.time() * 1000)}_{filename}")
                mp4_filename = f"wan2_{int(time.time() * 1000)}.mp4"
                mp4_path = os.path.join(OUTPUTS_DIR, mp4_filename)

                with urllib.request.urlopen(comfy_view_url, timeout=60) as resp:
                    with open(temp_input, "wb") as f_out:
                        f_out.write(resp.read())

                if convert_to_mp4(temp_input, mp4_path):
                    video_url = f"/api/video/{mp4_filename}"
                    filename = mp4_filename
                else:
                    video_url = f"/api/comfy-view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={file_type}"

                if os.path.exists(temp_input):
                    try:
                        os.remove(temp_input)
                    except Exception:
                        pass
            except Exception as conv_err:
                print(f"[Warning] MP4 conversion error: {conv_err}")
                video_url = f"/api/comfy-view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={file_type}"
        else:
            video_url = f"/api/comfy-view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={file_type}"

        # Persist generated video directly to SQLite database
        try:
            vid_bytes = b""
            if filename.lower().endswith(".mp4") and os.path.exists(os.path.join(OUTPUTS_DIR, filename)):
                with open(os.path.join(OUTPUTS_DIR, filename), "rb") as vf:
                    vid_bytes = vf.read()
            elif video_url:
                view_fetch_url = comfy_view_url if 'comfy_view_url' in locals() else f"{COMFYUI_BASE_URL}/view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={file_type}"
                with urllib.request.urlopen(view_fetch_url, timeout=60) as r:
                    vid_bytes = r.read()
            if vid_bytes:
                save_media_to_db("video", filename, prompt_text, vid_bytes, url=video_url)
        except Exception as db_vid_err:
            print(f"[SQL DB] Warning saving video to DB: {db_vid_err}")

        return jsonify({
            "status": "success",
            "prompt": prompt_text,
            "video_url": video_url,
            "filename": filename
        })

    except urllib.error.HTTPError as e:
        free_comfyui_memory()
        error_details = ""
        try:
            raw_err = e.read().decode("utf-8")
            err_obj = json.loads(raw_err)
            node_errors = err_obj.get("node_errors", {})
            if node_errors:
                first_node_id = next(iter(node_errors))
                node_err = node_errors[first_node_id]
                errors_list = node_err.get("errors", [])
                if errors_list:
                    error_details = errors_list[0].get("message", "")
            if not error_details:
                error_details = err_obj.get("error", {}).get("message") or err_obj.get("error") or raw_err
        except Exception:
            error_details = f"HTTP {e.code}: {e.reason}"
        return jsonify({"error": f"ComfyUI Error: {error_details}"}), 400

    except urllib.error.URLError as e:
        free_comfyui_memory()
        return jsonify({
            "error": "Cannot connect to ComfyUI Desktop at 127.0.0.1:8188. Please make sure ComfyUI Desktop is running!"
        }), 503
    except Exception as e:
        free_comfyui_memory()
        return jsonify({"error": f"Error running Wan 2.2: {str(e)}"}), 500


@app.route("/api/stop-video", methods=["POST"])
def stop_video_generation():
    """
    Immediately interrupt active ComfyUI video generation & unload model from memory.
    """
    try:
        req_interrupt = urllib.request.Request(
            f"{COMFYUI_BASE_URL}/interrupt",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req_interrupt, timeout=3) as res:
            pass
    except Exception:
        pass

    free_comfyui_memory()
    return jsonify({"status": "stopped", "message": "ComfyUI video generation interrupted and model unloaded."})


@app.route("/api/stop-image", methods=["POST"])
def stop_image_generation():
    """
    Immediately interrupt active ComfyUI generation & unload model from memory.
    """
    try:
        # Interrupt current generation
        req_interrupt = urllib.request.Request(
            f"{COMFYUI_BASE_URL}/interrupt",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req_interrupt, timeout=3) as res:
            pass
    except Exception:
        pass

    # Free model from memory completely
    free_comfyui_memory()
    return jsonify({"status": "stopped", "message": "ComfyUI generation interrupted and model unloaded."})



# ===========================================================================
# SQLite Database Endpoints (Chat History, Images & Videos)
# ===========================================================================

@app.route("/api/history", methods=["GET"])
def get_all_history():
    """Retrieve all chat sessions and their turns from the SQL database."""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT id, title, created_at, updated_at FROM sessions ORDER BY updated_at DESC")
        session_rows = cursor.fetchall()
        sessions = []
        for s_row in session_rows:
            s_id, title, c_at, u_at = s_row
            cursor.execute(
                "SELECT prompt, answer, is_image, image_url, is_video, video_url FROM turns WHERE session_id = ? ORDER BY turn_index ASC",
                (s_id,)
            )
            turns_rows = cursor.fetchall()
            turns = []
            for t in turns_rows:
                turns.append({
                    "prompt": t[0] or "",
                    "answer": t[1] or "",
                    "isImage": bool(t[2]),
                    "imageUrl": t[3],
                    "isVideo": bool(t[4]),
                    "videoUrl": t[5]
                })
            sessions.append({
                "id": s_id,
                "title": title or "Conversation",
                "timestamp": int((u_at or c_at or time.time()) * 1000),
                "turns": turns
            })
        conn.close()
        return jsonify({"status": "success", "history": sessions})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e), "history": []}), 500


@app.route("/api/history/save", methods=["POST"])
def save_chat_session():
    """Save or update a chat session and its turns in SQLite."""
    try:
        data = request.get_json(silent=True) or {}
        session_id = data.get("id")
        if not session_id:
            return jsonify({"error": "session id required"}), 400
        title = data.get("title", "Conversation")
        turns = data.get("turns", [])
        now = time.time()

        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO sessions (id, title, created_at, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET title = excluded.title, updated_at = excluded.updated_at""",
            (session_id, title, now, now)
        )
        cursor.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
        for idx, t in enumerate(turns):
            cursor.execute(
                """INSERT INTO turns (session_id, turn_index, prompt, answer, is_image, image_url, is_video, video_url, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id,
                    idx,
                    t.get("prompt", ""),
                    t.get("answer", ""),
                    1 if t.get("isImage") else 0,
                    t.get("imageUrl"),
                    1 if t.get("isVideo") else 0,
                    t.get("videoUrl"),
                    now
                )
            )
        conn.commit()
        conn.close()
        return jsonify({"status": "success", "session_id": session_id})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/history/<session_id>", methods=["DELETE"])
def delete_chat_session(session_id):
    """Delete a chat session and its turns from SQLite."""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
        cursor.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        cursor.execute("DELETE FROM media_files WHERE session_id = ?", (session_id,))
        conn.commit()
        conn.close()
        return jsonify({"status": "success", "deleted": session_id})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/history/clear", methods=["POST"])
def clear_all_history():
    """Clear all chat sessions, turns, and saved media from SQLite."""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("DELETE FROM turns")
        cursor.execute("DELETE FROM sessions")
        cursor.execute("DELETE FROM media_files")
        conn.commit()
        conn.close()
        return jsonify({"status": "success", "message": "History cleared from database."})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/db-media/<filename>", methods=["GET"])
def get_db_media(filename):
    """Retrieve saved image or video directly from the SQLite database."""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT media_type, data FROM media_files WHERE filename = ? ORDER BY id DESC LIMIT 1", (filename,))
        row = cursor.fetchone()
        conn.close()
        if not row or not row[1]:
            return jsonify({"error": "Media not found in database"}), 404
        media_type, data = row
        mimetype = "image/png" if media_type == "image" else "video/mp4"
        resp = Response(data, mimetype=mimetype)
        resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
        return resp
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/readme")
def serve_readme():
    """Serve README.md directly to the browser with clean text formatting."""
    readme_path = os.path.join(os.path.dirname(__file__), "README.md")
    if os.path.exists(readme_path):
        return send_file(readme_path, mimetype="text/plain; charset=utf-8")
    return "README.md not found.", 404


@app.route("/")
def index():
    """Serve frontend index.html."""
    return app.send_static_file("dashboard.html")



if __name__ == "__main__":
    from livereload import Server

    resolved = resolve_model_name()

    print("=" * 60)
    print(" ChatbotAI Backend with Ollama Qwen3-Coder (480B Cloud) & Live Web Search")
    print(f" Ollama URL: {OLLAMA_BASE_URL}")
    print(f" Active Model: {resolved}")
    print(" Running on: http://127.0.0.1:5000")
    print(" Live reload: Enabled")
    print("=" * 60)

    server = Server(app)

    # Automatically reload the browser when frontend files change
    server.watch("*.html")
    server.watch("*.css")
    server.watch("*.js")

    # Watch Python files for backend changes
    server.watch("*.py")

    server.serve(
        host="127.0.0.1",
        port=5000,
        debug=True
    )
