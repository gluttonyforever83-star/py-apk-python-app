# build_all.py — v2. Исправляет падения сборки.
# Запуск: python3 build_all.py

import os, subprocess, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
FILES = {}

FILES["main.py"] = r'''
import os, wave, threading
import numpy as np
from kivy.app import App
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.clock import Clock

try:
    from jnius import autoclass, cast, PythonJavaClass, java_method
    ANDROID = True
except ImportError:
    ANDROID = False

if ANDROID:
    PythonActivity = autoclass('org.kivy.android.PythonActivity')
    Context = autoclass('android.content.Context')
    WindowManager = autoclass('android.view.WindowManager')
    LayoutParams = autoclass('android.view.WindowManager$LayoutParams')
    Gravity = autoclass('android.view.Gravity')
    PixelFormat = autoclass('android.graphics.PixelFormat')
    Build = autoclass('android.os.Build')
    AudioManager = autoclass('android.media.AudioManager')
    MediaRecorder = autoclass('android.media.MediaRecorder')
    AudioFormat = autoclass('android.media.AudioFormat')
    AudioRecord = autoclass('android.media.AudioRecord')
    AudioTrack = autoclass('android.media.AudioTrack')
    AudioAttributes = autoclass('android.media.AudioAttributes')
    LinearLayoutJ = autoclass('android.widget.LinearLayout')
    ButtonJ = autoclass('android.widget.Button')
    View = autoclass('android.view.View')


def load_wav(path):
    with wave.open(path, 'rb') as w:
        ch = w.getnchannels()
        sw = w.getsampwidth()
        sr = w.getframerate()
        n = w.getnframes()
        raw = w.readframes(n)
    if sw != 2:
        raise ValueError("Только 16-bit PCM")
    data = np.frombuffer(raw, dtype=np.int16)
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1).astype(np.int16)
    return data, sr


class AudioService:
    def __init__(self):
        self.record = None
        self.track = None
        self.running = False
        self.thread = None
        self.sr = 44100
        self.buf_frames = 1024
        self.sample = None
        self.active = False
        self.pos = 0
        self.lock = threading.Lock()

    def start(self):
        if not ANDROID or self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=2)
        self.thread = None

    def _loop(self):
        min_rec = AudioRecord.getMinBufferSize(
            self.sr, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        rec_buf = max(min_rec * 2, self.buf_frames * 8)
        self.record = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            self.sr, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, rec_buf)

        attrs = AudioAttributes.Builder() \
            .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION) \
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
        fmt = AudioFormat.Builder() \
            .setSampleRate(self.sr) \
            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO) \
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build()
        min_tr = AudioTrack.getMinBufferSize(
            self.sr, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
        self.track = AudioTrack.Builder() \
            .setAudioAttributes(attrs) \
            .setAudioFormat(fmt) \
            .setBufferSizeInBytes(max(min_tr * 2, self.buf_frames * 8)) \
            .setTransferMode(AudioTrack.MODE_STREAM).build()

        self.record.startRecording()
        self.track.play()

        try:
            am = PythonActivity.mActivity.getSystemService(Context.AUDIO_SERVICE)
            am = cast('android.media.AudioManager', am)
            am.setMode(AudioManager.MODE_IN_COMMUNICATION)
            am.setSpeakerphoneOn(True)
        except Exception as e:
            print("AudioManager:", e)

        while self.running:
            buf = np.zeros(self.buf_frames, dtype=np.int16)
            n = self.record.read(buf, 0, self.buf_frames)
            if n <= 0:
                continue
            with self.lock:
                if self.active and self.sample is not None:
                    end = min(n, len(self.sample) - self.pos)
                    if end > 0:
                        mix = buf[:end].astype(np.int32) + self.sample[self.pos:self.pos+end].astype(np.int32)
                        mix = np.clip(mix, -32768, 32767).astype(np.int16)
                        buf[:end] = mix
                        self.pos += end
                    if self.pos >= len(self.sample):
                        self.active = False
                        self.pos = 0
            self.track.write(buf, 0, n)

        self.record.stop(); self.record.release()
        self.track.stop(); self.track.release()

    def load_sample(self, path):
        data, sr = load_wav(path)
        with self.lock:
            self.sample = data
            self.sr = sr

    def trigger(self):
        with self.lock:
            if self.sample is not None:
                self.active = True
                self.pos = 0


def add_overlay(view):
    if not ANDROID:
        return None
    activity = PythonActivity.mActivity
    wm = activity.getSystemService(Context.WINDOW_SERVICE)
    wm = cast('android.view.WindowManager', wm)
    typ = LayoutParams.TYPE_APPLICATION_OVERLAY if Build.VERSION.SDK_INT >= 26 else LayoutParams.TYPE_PHONE
    params = LayoutParams(
        LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT, typ,
        LayoutParams.FLAG_NOT_FOCUSABLE | LayoutParams.FLAG_LAYOUT_IN_SCREEN,
        PixelFormat.TRANSLUCENT)
    params.gravity = Gravity.TOP | Gravity.START
    params.x = 30; params.y = 200
    wm.addView(view, params)
    return wm


def remove_overlay(wm, view):
    if wm and view:
        try:
            wm.removeView(view)
        except Exception:
            pass


class SoundPadApp(App):
    def build(self):
        self.audio = AudioService()
        self.wm = None
        self.overlay_view = None
        self.samples = []

        root = BoxLayout(orientation='vertical', padding=20, spacing=10)
        root.add_widget(Label(text='SoundPad', font_size='24sp', size_hint=(1, 0.08)))
        self.status = Label(text='Готов.', size_hint=(1, 0.08))
        root.add_widget(self.status)

        scroll = ScrollView(size_hint=(1, 0.55))
        self.list_box = BoxLayout(orientation='vertical', size_hint_y=None, spacing=8)
        self.list_box.bind(minimum_height=self.list_box.setter('height'))
        scroll.add_widget(self.list_box)
        root.add_widget(scroll)

        b1 = Button(text='Запустить аудио', size_hint=(1, 0.09))
        b1.bind(on_press=self.start_audio)
        root.add_widget(b1)

        b2 = Button(text='Показать оверлей', size_hint=(1, 0.09))
        b2.bind(on_press=self.toggle_overlay)
        root.add_widget(b2)

        b3 = Button(text='Остановить', size_hint=(1, 0.09))
        b3.bind(on_press=self.stop_audio)
        root.add_widget(b3)

        Clock.schedule_once(lambda dt: self.scan_samples(), 0.5)
        return root

    def scan_samples(self):
        base = os.path.join(os.getcwd(), 'samples')
        if ANDROID:
            base = os.path.join(PythonActivity.mActivity.getFilesDir().getAbsolutePath(), 'samples')
        os.makedirs(base, exist_ok=True)
        self.samples = []
        for f in sorted(os.listdir(base)):
            if f.lower().endswith('.wav'):
                self.samples.append(os.path.join(base, f))
        self.list_box.clear_widgets()
        if not self.samples:
            self.list_box.add_widget(Label(text='Нет .wav в samples/', size_hint_y=None, height=40))
        for p in self.samples:
            b = Button(text=os.path.basename(p), size_hint_y=None, height=64)
            b.bind(on_press=lambda inst, path=p: self.play_sample(path))
            self.list_box.add_widget(b)
        self.status.text = f'Найдено: {len(self.samples)}'

    def play_sample(self, path):
        self.audio.load_sample(path)
        self.audio.trigger()
        self.status.text = f'Играет: {os.path.basename(path)}'

    def start_audio(self):
        if not ANDROID:
            self.status.text = 'Не Android.'
            return
        self.audio.start()
        self.status.text = 'Аудио запущено.'

    def stop_audio(self):
        self.audio.stop()
        self.status.text = 'Аудио остановлено.'

    def toggle_overlay(self):
        if not ANDROID:
            return
        if self.overlay_view is not None:
            remove_overlay(self.wm, self.overlay_view)
            self.overlay_view = None
            self.wm = None
            self.status.text = 'Оверлей скрыт.'
            return
        try:
            activity = PythonActivity.mActivity
            ll = LinearLayoutJ(activity)
            ll.setOrientation(LinearLayoutJ.VERTICAL)
            ll.setBackgroundColor(0xAA000000)
            for p in self.samples:
                bj = ButtonJ(activity)
                bj.setText(os.path.basename(p))
                bj.setOnClickListener(self._make_click(p))
                ll.addView(bj)
            bc = ButtonJ(activity)
            bc.setText('X')
            bc.setOnClickListener(self._make_close())
            ll.addView(bc)
            self.overlay_view = ll
            self.wm = add_overlay(ll)
            self.status.text = 'Оверлей показан.'
        except Exception as e:
            self.status.text = f'Ошибка: {e}'

    def _make_click(self, path):
        if not ANDROID:
            return None
        class ClickListener(PythonJavaClass):
            __javainterfaces__ = ['android/view/View$OnClickListener']
            __javacontext__ = 'app'
            def __init__(self, app, p):
                super().__init__()
                self.app = app
                self.p = p
            @java_method('(Landroid/view/View;)V')
            def onClick(self, v):
                self.app.play_sample(self.p)
        return ClickListener(self, path)

    def _make_close(self):
        if not ANDROID:
            return None
        class CloseListener(PythonJavaClass):
            __javainterfaces__ = ['android/view/View$OnClickListener']
            __javacontext__ = 'app'
            def __init__(self, app):
                super().__init__()
                self.app = app
            @java_method('(Landroid/view/View;)V')
            def onClick(self, v):
                self.app.toggle_overlay()
        return CloseListener(self)


if __name__ == '__main__':
    SoundPadApp().run()
'''

FILES["buildozer.spec"] = '''[app]
title = SoundPad
package.name = soundpad
package.domain = com.noob
source.dir = .
source.include_exts = py,png,jpg,kv,atlas,wav
version = 1.0
requirements = python3==3.11.7,kivy==2.3.0,pyjnius==1.6.1,numpy==1.26.4
orientation = portrait
fullscreen = 0

[android]
android.permissions = RECORD_AUDIO,SYSTEM_ALERT_WINDOW,FOREGROUND_SERVICE,MODIFY_AUDIO_SETTINGS,POST_NOTIFICATIONS
android.api = 33
android.minapi = 24
android.ndk = 25b
android.ndk_api = 24
android.sdk = 24
android.buildtools = 30.0.3
android.use_aapt2 = True
android.arch = arm64-v8a
p4a.branch = master

[buildozer]
log_level = 2
warn_on_root = 1
'''

FILES[".github/workflows/build-apk.yml"] = '''name: Build SoundPad APK
on: [push, workflow_dispatch]

jobs:
  build:
    runs-on: ubuntu-22.04
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python 3.11
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Install system dependencies
        run: |
          sudo apt-get update
          sudo apt-get install -y \\
            git zip unzip openjdk-17-jdk \\
            autoconf libtool pkg-config \\
            zlib1g-dev libncurses5-dev libncursesw5-dev libtinfo5 \\
            cmake libffi-dev libssl-dev

      - name: Install buildozer and pinned deps
        run: |
          pip install --upgrade pip
          pip install buildozer==1.5.0
          pip install cython==0.29.33
          pip install "sh>=1.10,<2.0"
          pip install "python-for-android==2024.1.21"

      - name: Clean cache
        run: |
          rm -rf .buildozer
          rm -rf ~/.buildozer

      - name: Build APK
        run: |
          yes | buildozer -v android debug 2>&1 | tee build.log

      - name: Upload APK
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: soundpad-apk
          path: bin/*.apk

      - name: Upload log
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: build-log
          path: build.log
'''

FILES["samples/.gitkeep"] = ""

FILES["README.md"] = '''# SoundPad
1. Положи .wav (16-bit PCM) в samples/
2. Push в репозиторий
3. GitHub Actions соберёт APK
4. Скачай из Artifacts (soundpad-apk)
5. Если упало — скачай build-log и покажи последние 50 строк
'''

def write_files():
    for rel, content in FILES.items():
        path = os.path.join(ROOT, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content.lstrip("\n"))
        print(f"wrote {rel}")

def main():
    write_files()
    print("\nГотово. Push в репо. Если снова упадёт — качай build-log из Artifacts.")

if __name__ == "__main__":
    main()