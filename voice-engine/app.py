import gradio as gr
import numpy as np
import spaces
from pocket_tts_turkish import TurkishTTS

tts = None
VOICE_IDS = ["male_1", "male_2", "male_3", "female_1", "female_2", "female_3"]
EMOTIONS = ["nötr", "mutlu", "üzgün", "kızgın", "şaşkın", "sakin"]

def get_tts():
    global tts
    if tts is None:
        tts = TurkishTTS.from_pretrained(device="cuda")
    return tts

@spaces.GPU(duration=120)
def synthesize(text: str, voice: str, emotion: str):
    text = (text or "").strip()
    if not text:
        raise gr.Error("Lütfen seslendirilecek bir metin yaz.")
    if voice not in VOICE_IDS:
        raise gr.Error("Geçersiz ses profili.")
    if len(text) > 3000:
        raise gr.Error("Metin en fazla 3000 karakter olabilir.")
    engine = get_tts()
    kwargs = {"voice": voice}
    if emotion and emotion != "nötr":
        kwargs["emotion"] = emotion
    audio = np.asarray(engine.generate(text, **kwargs), dtype=np.float32)
    audio = np.clip(audio, -1.0, 1.0)
    return (int(engine.sample_rate), audio)

with gr.Blocks(title="DUB LAJ Turkish Voice Engine") as demo:
    gr.Markdown("# DUB LAJ · Türkçe Ses Motoru\nAltı yerleşik Türkçe ses profili. İlk üretimde modelin yüklenmesi biraz sürebilir.")
    text = gr.Textbox(label="Metin", lines=4, max_lines=12, placeholder="Türkçe metni buraya yaz…")
    with gr.Row():
        voice = gr.Dropdown(choices=VOICE_IDS, value="female_1", label="Ses profili")
        emotion = gr.Dropdown(choices=EMOTIONS, value="nötr", label="Duygu")
    run = gr.Button("Türkçe ses oluştur", variant="primary")
    audio = gr.Audio(label="Oluşturulan ses", type="numpy")
    run.click(synthesize, inputs=[text, voice, emotion], outputs=audio, api_name="synthesize")

demo.queue()
demo.launch()
