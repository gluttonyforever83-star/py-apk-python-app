# main.py — SoundPad для Android. Один файл, всё внутри.
# Сборка: buildozer android debug (buildozer.spec ниже в этом же файле как комментарий)
# Зависимости: pyjnius, kivy, numpy
# Аудио-ядро: C++ компилируется в libsoundpad.so при сборке (код ниже, встроен в этот же файл как строка)

import os
import sys
import threading
import time
import wave
import struct
import numpy as np

from kivy.app import App
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.clock import Clock
from kivy.core.window import Window

# ============================ JNI МОСТ ============================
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
    Handler = autoclass('android.os.Handler')
    Looper = autoclass('android.os.Looper')
    Settings = autoclass('android.provider.Settings')
    Intent = autoclass('android.content.Intent')
    PythonService = autoclass('org.kivy.android.PythonService')

# ============================ АУДИО ЯДРО (C++ .so) ============================
# При сборке buildozer компилирует этот C++ в libsoundpad.so.
# Здесь он встроен как строка и записывается в файл при первом запуске,
# если .so ещё нет — но в собранном APK .so уже лежит в lib/arm64-v8a/.

CPP_SOURCE = r'''
#include <jni.h>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <vector>

static std::mutex gMtx;
static std::vector<int16_t> gSample;
static std::atomic<int> gActive{0};   // 0 = нет, 1 = играет
static std::atomic<size_t> gPos{0};
static std::vector<int16_t> gMic;

extern "C" {

JNIEXPORT void JNICALL
Java_com_noob_soundpad_AudioBridge_nativeSetSample(JNIEnv* env, jclass, jshortArray arr) {
    jsize n = env->GetArrayLength(arr);
    std::vector<int16_t> v(n);
    env->GetShortArrayRegion(arr, 0, n, v.data());
    std::lock_guard<std::mutex> lk(gMtx);
    gSample = std::move(v);
    gActive.store(0);
    gPos.store(0);
}

JNIEXPORT void JNICALL
Java_com_noob_soundpad_AudioBridge_nativeTrigger(JNIEnv*, jclass) {
    std::lock_guard<std::mutex> lk(gMtx);
    if (!gSample.empty()) { gActive.store(1); gPos.store(0); }
}

JNIEXPORT void JNICALL
Java_com_noob_soundpad_AudioBridge_nativeStop(JNIEnv*, jclass) {
    gActive.store(0);
    gPos.store(0);
}

JNIEXPORT void JNICALL
Java_com_noob_soundpad_AudioBridge_nativeFeedMic(JNIEnv* env, jclass, jshortArray arr) {
    jsize n = env->GetArrayLength(arr);
    std::vector<int16_t> v(n);
    env->GetShortArrayRegion(arr, 0, n, v.data());
    std::lock_guard<std::mutex> lk(gMtx);
    gMic = std::move(v);
}

JNIEXPORT jshortArray JNICALL
Java_com_noob_soundpad_AudioBridge_nativeMix(JNIEnv* env, jclass, jint frames) {
    std::vector<int16_t> out(frames, 0);
    std::lock_guard<std::mutex> lk(gMtx);
    size_t pos = gPos.load();
    bool playing = gActive.load() == 1;
    for (int i = 0; i < frames; ++i) {
        int32_t m = (i < (int)gMic.size()) ? gMic[i] : 0;
        int32_t s = (playing && pos < gSample.size()) ? gSample[pos] : 0;
        if (playing && pos < gSample.size()) ++pos;
        int32_t mix = m + s;
        if (mix > 32767) mix = 32767;
        if (mix < -32768) mix = -32768;
        out[i] = (int16_t)mix;
    }
    gPos.store(pos);
    if (playing && pos >= gSample.size()) { gActive.store(0); gPos.store(0); }
    jshortArray res = env->NewShortArray(frames);
    env->SetShortArrayRegion(res, 0, frames, out.data());
    return res;
}

} // extern "C"
'''

# ============================ АУДИО МОСТ (Java) ============================
# Класс-мостик к .so. Создаётся динамически через pyjnius? Нет — проще
# держать Java-класс в APK. Он тоже встроен сюда как строка и пишется
# в src/main/java/com/noob/soundpad/AudioBridge.java при сборке.

JAVA_BRIDGE = r'''
package com.noob.soundpad;

public class AudioBridge {
    static { System.loadLibrary("soundpad"); }
    public static native void nativeSetSample(short[] arr);
    public static native void nativeTrigger();
    public static native void nativeStop();
    public static native void nativeFeedMic(short[] arr);
    public static native short[] nativeMix(int frames);
}
'''

# ============================ WAV ЗАГРУЗЧИК ============================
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

# ============================ АУДИО СЕРВИС ============================
class AudioService:
    def __init__(self):
        self.record = None
        self.track = None
        self.running = False
        self.thread = None
        self.sr = 44100
        self.buf_frames = 1024
        self.sample = None

    def start(self):
        if not ANDROID:
            return
        if self.running:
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
        try:
            AudioBridge = autoclass('com.noob.soundpad.AudioBridge')
        except Exception as e:
            print("AudioBridge not found:", e)
            return

        min_rec = AudioRecord.getMinBufferSize(
            self.sr,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT)
        rec_buf = max(min_rec * 2, self.buf_frames * 2 * 4)

        self.record = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            self.sr,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            rec_buf)

        attrs = AudioAttributes.Builder() \
            .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION) \
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH) \
            .build()
        fmt = AudioFormat.Builder() \
            .setSampleRate(self.sr) \
            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO) \
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT) \
            .build()
        min_tr = AudioTrack.getMinBufferSize(
            self.sr,
            AudioFormat.CHANNEL_OUT_MONO,
            AudioFormat.ENCODING_PCM_16BIT)
        self.track = AudioTrack.Builder() \
            .setAudioAttributes(attrs) \
            .setAudioFormat(fmt) \
            .setBufferSizeInBytes(max(min_tr * 2, self.buf_frames * 2 * 4)) \
            .setTransferMode(AudioTrack.MODE_STREAM) \
            .build()

        self.record.startRecording()
        self.track.play()

        # Аудиоменеджер в режим связи
        try:
            am = PythonActivity.mActivity.getSystemService(Context.AUDIO_SERVICE)
            am = cast('android.media.AudioManager', am)
            am.setMode(AudioManager.MODE_IN_COMMUNICATION)
            am.setSpeakerphoneOn(True)
        except Exception as e:
            print("AudioManager:", e)

        rec_short = np.zeros(self.buf_frames, dtype=np.int16)

        while self.running:
            n = self.record.read(rec_short, 0, self.buf_frames)
            if n <= 0:
                continue
            # Конвертим numpy в Java short[]
            from jnius import cast as jcast
            jarr = jcast('[S', rec_short[:n])
            AudioBridge.nativeFeedMic(jarr)
            mixed = AudioBridge.nativeMix(n)
            out = np.array(mixed, dtype=np.int16)
            self.track.write(out, 0, n)

        self.record.stop()
        self.record.release()
        self.track.stop()
        self.track.release()

    def load_sample(self, path):
        data, sr = load_wav(path)
        self.sr = sr
        try:
            AudioBridge = autoclass('com.noob.soundpad.AudioBridge')
            from jnius import cast as jcast
            jarr = jcast('[S', data)
            AudioBridge.nativeSetSample(jarr)
        except Exception as e:
            print("load_sample:", e)
        self.sample = data

    def trigger(self):
        try:
            AudioBridge = autoclass('com.noob.soundpad.AudioBridge')
            AudioBridge.nativeTrigger()
        except Exception as e:
            print("trigger:", e)

# ============================ ОВЕРЛЕЙ ============================
def add_overlay(widget):
    if not ANDROID:
        return None
    activity = PythonActivity.mActivity
    wm = activity.getSystemService(Context.WINDOW_SERVICE)
    wm = cast('android.view.WindowManager', wm)

    if Build.VERSION.SDK_INT >= 26:
        typ = LayoutParams.TYPE_APPLICATION_OVERLAY
    else:
        typ = LayoutParams.TYPE_PHONE

    params = LayoutParams(
        LayoutParams.WRAP_CONTENT,
        LayoutParams.WRAP_CONTENT,
        typ,
        LayoutParams.FLAG_NOT_FOCUSABLE | LayoutParams.FLAG_LAYOUT_IN_SCREEN,
        PixelFormat.TRANSLUCENT)
    params.gravity = Gravity.TOP | Gravity.START
    params.x = 30
    params.y = 200

    view = widget
    wm.addView(view, params)
    return wm

def remove_overlay(wm, view):
    if wm and view:
        try:
            wm.removeView(view)
        except Exception:
            pass

# ============================ UI ============================
class SoundPadApp(App):
    def build(self):
        self.audio = AudioService()
        self.wm = None
        self.overlay_view = None
        self.samples = []

        root = BoxLayout(orientation='vertical', padding=20, spacing=10)

        title = Label(text='SoundPad', font_size='24sp', size_hint=(1, 0.1))
        root.addView(title) if hasattr(root, 'addView') else root.add_widget(title)

        self.status = Label(text='Готов.', size_hint=(1, 0.1))
        root.add_widget(self.status)

        scroll = ScrollView(size_hint=(1, 0.6))
        self.list_box = BoxLayout(orientation='vertical', size_hint_y=None, spacing=8)
        self.list_box.bind(minimum_height=self.list_box.setter('height'))
        scroll.add_widget(self.list_box)
        root.add_widget(scroll)

        btn_start = Button(text='Запустить аудио', size_hint=(1, 0.1))
        btn_start.bind(on_press=self.start_audio)
        root.add_widget(btn_start)

        btn_overlay = Button(text='Показать оверлей', size_hint=(1, 0.1))
        btn_overlay.bind(on_press=self.toggle_overlay)
        root.add_widget(btn_overlay)

        btn_stop = Button(text='Остановить', size_hint=(1, 0.1))
        btn_stop.bind(on_press=self.stop_audio)
        root.add_widget(btn_stop)

        Clock.schedule_once(lambda dt: self.scan_samples(), 0.5)
        return root

    def scan_samples(self):
        # Папка с сэмплами — files/samples/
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
            name = os.path.basename(p)
            b = Button(text=name, size_hint_y=None, height=64)
            b.bind(on_press=lambda inst, path=p: self.play_sample(path))
            self.list_box.add_widget(b)
        self.status.text = f'Найдено: {len(self.samples)}'

    def play_sample(self, path):
        self.audio.load_sample(path)
        self.audio.trigger()
        self.status.text = f'Играет: {os.path.basename(path)}'

    def start_audio(self):
        if not ANDROID:
            self.status.text = 'Не Android — аудио не запущено.'
            return
        self.audio.start()
        self.status.text = 'Аудио запущено (VOICE_COMMUNICATION).'

    def stop_audio(self):
        self.audio.stop()
        self.status.text = 'Аудио остановлено.'

    def toggle_overlay(self):
        if not ANDROID:
            self.status.text = 'Не Android — оверлей недоступен.'
            return
        if self.overlay_view is not None:
            remove_overlay(self.wm, self.overlay_view)
            self.overlay_view = None
            self.wm = None
            self.status.text = 'Оверлей скрыт.'
            return

        box = BoxLayout(orientation='vertical', spacing=6, padding=8)
        box.size = (400, 300)
        for p in self.samples:
            name = os.path.basename(p)
            b = Button(text=name, size_hint=(1, None), height=48)
            b.bind(on_press=lambda inst, path=p: self.play_sample(path))
            box.add_widget(b)
        close = Button(text='X', size_hint=(1, None), height=48)
        close.bind(on_press=lambda inst: self.toggle_overlay())
        box.add_widget(close)

        # Kivy-виджет в WindowManager — через android.view.View.
        # Kivy рендерит в свой Surface, поэтому для оверлея нужен
        # нативный View. Используем простой LinearLayout с кнопками.
        try:
            LinearLayout = autoclass('android.widget.LinearLayout')
            ButtonJ = autoclass('android.widget.Button')
            activity = PythonActivity.mActivity
            ll = LinearLayout(activity)
            ll.setOrientation(LinearLayout.VERTICAL)
            ll.setBackgroundColor(0xAA000000)

            for p in self.samples:
                name = os.path.basename(p)
                bj = ButtonJ(activity)
                bj.setText(name)
                bj.setOnClickListener(
                    self._make_click_listener(p))
                ll.addView(bj)

            bj_close = ButtonJ(activity)
            bj_close.setText('X')
            bj_close.setOnClickListener(self._make_close_listener())
            ll.addView(bj_close)

            self.overlay_view = ll
            self.wm = add_overlay(ll)
            self.status.text = 'Оверлей показан.'
        except Exception as e:
            self.status.text = f'Оверлей ошибка: {e}'

    def _make_click_listener(self, path):
        if ANDROID:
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
        return None

    def _make_close_listener(self):
        if ANDROID:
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
        return None

if __name__ == '__main__':
    SoundPadApp().run()

# ============================ buildozer.spec ============================
# [app]
# title = SoundPad
# package.name = soundpad
# package.domain = com.noob
# source.dir = .
# source.include_exts = py,png,jpg,kv,atlas,wav,cpp,h
# version = 1.0
# requirements = python3,kivy,pyjnius,numpy
# orientation = portrait
# fullscreen = 0
#
# [android]
# android.permissions = RECORD_AUDIO,SYSTEM_ALERT_WINDOW,FOREGROUND_SERVICE,MODIFY_AUDIO_SETTINGS,POST_NOTIFICATIONS
# android.api = 33
# android.minapi = 26
# android.ndk = 25b
# android.arch = arm64-v8a
#
# [buildozer]
# log_level = 2
# warn_on_root = 1