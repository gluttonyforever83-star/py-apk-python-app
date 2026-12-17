[app]
title = Python App
package.name = apythonapp
package.domain = com.webapp
source.dir = .
source.include_exts = py,png,jpg,jpeg,kv,atlas,json,txt,ttf,otf,wav,mp3,ogg,gif,webp,xml,csv
source.exclude_dirs = .git,.github,bin,.buildozer,__pycache__,venv,.venv
version = 1.0
requirements = python3,kivy,numpy,pyjnius
orientation = all
fullscreen = 0
android.permissions = INTERNET,WRITE_EXTERNAL_STORAGE,READ_EXTERNAL_STORAGE
android.api = 33
android.minapi = 24
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True
android.sdk_path = /usr/local/lib/android/sdk
android.skip_update = True
android.numeric_version = __VC__
android.release_artifact = apk

[buildozer]
log_level = 2
warn_on_root = 1
