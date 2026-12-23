# ChatbotAI - Multi-Modal AI Platform

An advanced Multi-Modal AI Platform featuring **Offline GPU Generation** (Ollama + ComfyUI) and **Online Cloud Generation** (Groq, OpenRouter, Google Gemini).

> **Note:** To keep Offline Text, Image, and Video Generation working, keep **ComfyUI** and **Ollama** running in the background—do not close them while generating.
>
> **Disclaimer:** Offline models consume significant RAM and GPU VRAM. Make sure your system meets the hardware requirements, or use **Online Cloud Mode** on any device.

---

## 🌟 Key Features

1. **Dual Execution Modes:**
   - 🌐 **Online Cloud Mode:** Instant, zero-install AI chat using **Groq**, **OpenRouter**, and **Google Gemini** APIs with automatic silent fallback.
   - 💻 **Offline Local Mode:** 100% private local inference using your own PC's GPU/RAM with **Ollama** and **ComfyUI**.

2. **Supported AI Capabilities:**
   - 🧠 **Text & Code Generation:** Qwen3-Coder via Ollama (Offline) or Groq / OpenRouter / Gemini (Online).
   - 🎨 **Image Generation:** FLUX.1-Schnell (`fp8`) via ComfyUI (Offline).
   - 🎬 **Video Generation:** Wan 2.2 TI2V-5B (`MP4` output) via ComfyUI + FFmpeg (Offline).
   - 🛡️ **Cybersecurity Intelligence:** Qwen3.8-27B-Uncensored-Cyber via Ollama (Offline).

---

## 🧭 How to Use the Complete Website (Super Easy Step-by-Step Guide)

### Step 1: Open the Website & Pick Your Mode
When you open the website (either your deployed Render URL or `http://127.0.0.1:5000` locally), a welcome popup asks you to choose:
- **Online Cloud Mode** → Best for fast text & code chat from anywhere without needing a GPU.
- **Offline Local Mode** → Best for private local chat, image generation, and video generation on your PC.

*(You can also switch between **Online** and **Offline** anytime using the toggle button at the bottom of the left sidebar.)*

---

### Step 2: Using Online Cloud Mode
1. Click **Online Cloud Mode** on the welcome screen.
2. It starts **immediately** using the API keys configured on the server (Render Environment Variables: `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`).
3. Type your question or coding request in the chat box and press **Enter** (or click **Send**).
   - If one cloud provider is busy or hits a limit, the backend automatically and silently switches to the next available provider (**Groq → OpenRouter → Gemini**).
   - *(Note: If you ever want visitors to enter their own API keys in the browser again, the original "Connect Cloud API Keys" modal code is saved in `preserved_cloud_api_keys_ui.txt`.)*

---

### Step 3: Using Offline Local Mode (Smart Check & Auto-Download)

> **⚠️ Important (If You Are Visiting the Online Render Website):**  
> When you open the deployed website on **Render** (or any online cloud platform), **Offline Local Mode cannot run on the cloud server** because Render does not have access to your PC, local GPU, Ollama, or ComfyUI.  
> To use **Offline Local Mode**:
> 1. Download or clone the complete code onto your own PC from [https://github.com/pednekarsahil/aichatbot](https://github.com/pednekarsahil/aichatbot).
> 2. Follow the **Running Locally** and **Local Offline Setup Reference** steps below to install Python dependencies, Ollama, and ComfyUI.
> 3. Run `python backend.py` on your PC and open `http://127.0.0.1:5000`.

1. Click **Offline Local Mode** on the welcome screen (when running locally on your PC).
2. **Automatic Check:**
   - If all required software and models are already installed and downloaded, Ollama and ComfyUI start automatically and open the workspace.
   - If any software or model is missing, the **Offline Setup & Downloads Required** screen opens showing **only** what is missing (already-downloaded models are skipped automatically).
   - Required folders on your `D:` drive (for example `D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models` or `D:\Comfy-Desktop\ComfyUI-Shared\models`, and `D:\softwares\.ollama\models`) are **created automatically** if they were deleted.
3. **Choose What to Do Next (You Are Never Blocked):**
   - **Download Only What You Want:** Check or uncheck models based on their **Use** (`Text & Code Chat`, `Image Generation`, `Video Generation`), then click **Auto-Download to Folder** on an individual card or **Download Selected** at the bottom. A live progress bar tracks the download straight into the exact folder.
   - **Manual Download:** Click **Manual Link** if you prefer downloading in your browser and placing the file into the **Exact Folder** shown on the card.
   - **Keep Working Without Downloading:** Click **Continue with Available Models** to start Offline Mode right away using the models you already have (e.g., generate images/videos with FLUX.1 and Wan 2.2 even if Qwen3-Coder is not downloaded yet).
   - **Go Back:** Click the **← Back Arrow** at the top-left of the modal anytime to return and choose **Online Cloud Mode** instead.

---

### Step 4: Chatting & Generating Media in the Workspace
1. **Ask Anything / Write Code:** Type in the prompt box at the bottom and press **Enter** to stream responses with formatted code blocks and copy buttons.
2. **Generate Images / Videos (Offline Mode):** Use the image or video prompt mode/options in the interface to generate photorealistic images (**FLUX.1**) or MP4 videos (**Wan 2.2**).
3. **Manage History:** Open the left sidebar drawer to view past chats, start a new chat, or delete old conversations.

---

## 🚀 Running Locally & Deploying on Render

### Run Locally
1. Clone this repository:
   ```bash
   git clone https://github.com/pednekarsahil/aichatbot.git
   cd aichatbot
   ```
2. Install Python dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Start the application:
   ```bash
   python backend.py
   ```
4. Open `http://127.0.0.1:5000` in your web browser.

### Add API Keys on Render (For Online Cloud Mode)
1. Open your service in the [Render Dashboard](https://dashboard.render.com).
2. Go to **Environment** → **Environment Variables**.
3. Add **any one, two, or all three** of the following keys:
   - `GROQ_API_KEY` = `gsk_...`
   - `OPENROUTER_API_KEY` = `sk-or-v1-...`
   - `GEMINI_API_KEY` = `AIzaSy...`
4. Click **Save Changes** — Render will redeploy and Online Mode will work automatically.

---

## 💻 Local Offline Setup Reference (Ollama & ComfyUI)

### 1. Ollama (Text & Cybersecurity Models)
- Download and install [Ollama for Windows](https://ollama.com/download/windows).
- Pull models manually (or use **Auto-Download to Folder** in the UI):
  ```bash
  ollama run qwen3-coder:30b
  # or for cybersecurity model:
  ollama run hf.co/philbert440/Qwen3.8-27B-Uncensored-Cyber-GGUF:Q4_K_M
  ```
- Ollama runs locally at `http://127.0.0.1:11434`.

### 2. ComfyUI (Image & Video Models)
- Download and install [ComfyUI Desktop](https://comfy.org/download/).
- **FLUX.1 Schnell (Image Generation):**
  - Download: [flux1-schnell-fp8.safetensors](https://huggingface.co/Comfy-Org/Flux-1-Schnell/resolve/main/flux1-schnell-fp8.safetensors?download=true)
  - Save in: `ComfyUI\models\checkpoints\flux1-schnell-fp8.safetensors`
- **Wan 2.2 TI2V-5B (Video Generation):**
  1. **Main Video Diffusion Model:** [wan2.2_ti2v_5B_fp16.safetensors](https://huggingface.co/Comfy-Org/Wan-2.2/resolve/main/split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors?download=true)  
     Save in: `ComfyUI\models\diffusion_models\`
  2. **Text Encoder:** [umt5_xxl_fp8_e4m3fn_scaled.safetensors](https://huggingface.co/Comfy-Org/Wan-2.2/resolve/main/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors?download=true)  
     Save in: `ComfyUI\models\text_encoders\`
  3. **VAE:** `wan2.2_vae.safetensors`  
     Save in: `ComfyUI\models\vae\`
- ComfyUI runs locally at `http://127.0.0.1:8188`.
