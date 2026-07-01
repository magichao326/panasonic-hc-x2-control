"""
Panasonic HC-X2 / HC-X20 P2Control HC-ROP Client

2026-05-06 v2 重寫 — 對齊 elianterelle/p2-camera-connection 的協議實作 + 我們的多機/quantum 知識：
  - **Auth-once**：handshake 後 auth_token + session_id 重用，每個 cam_ctl 只 1 個 round-trip（v1 是 2 個）
  - **UDP 49153 telemetry**：listener thread + 12-bit float decoder + OpticalSetting (0x06) / CameraStatus (0x0A)
  - **`$Connect:=Off`**：graceful disconnect
  - **`$FcSpd:=N` / `$ZmSpd:=N`**：拿掉錯誤的 `+` 前綴
  - **Auto-reconnect**：socket close 自動重連（背景 thread）
  - **新增命令**：Tally / Menu / DispOut / FcStep / ZmStep / Ped step

Protocol：
- TCP 49152: Control channel (XML)
- UDP <env.RTInfo.Port>: Telemetry status push（HC-X2 通常 49153）
- UDP fragmented (動態 src port): Live Preview Video Stream
- Auth: HTTP Digest 簡化版 — HA1=MD5(user:realm:pass), Token=MD5(HA1:nonce)
- Init: Login → Realm/Nonce → Auth + Query env → recv env → Auth + Connect:=On + MyName → recv SessionID
- 後續 cmd: 重用 auth_token + session_id（不再每次 Login）

Usage:
    # HC-ROP USER ACCOUNT credentials you set on the camera
    # (NETWORK > IP REMOTE > USER ACCOUNT). Password must be 8-15 chars.
    cam = HCROPClient("192.168.1.50", "your_user", "your_password")
    cam.connect()
    cam.cam_ctl("$Awb:?")
    cam.set_red_gain(30)
    cam.get_full_state()        # UDP cached state（merged optical + camera）
    cam.disconnect()
"""

import socket
import hashlib
import re
import struct
import threading
import time
from collections import deque

DEFAULT_PORT = 49152
DEFAULT_KP_ALIVE = 5.0
DEFAULT_UDP_POLL = 5.0
RECV_BUF = 8192
RECV_TIMEOUT = 2.0
CONNECT_TIMEOUT = 5.0


# === UDP Notification Types (Elian 解出) ===
UDP_TYPE_EVENT = 0x00
UDP_TYPE_TIMECODE = 0x01
UDP_TYPE_P2_CARD_RESIDUAL = 0x02
UDP_TYPE_POWER = 0x03
UDP_TYPE_AUDIO = 0x04
UDP_TYPE_OPTICAL_SETTING = 0x06
UDP_TYPE_STATUS = 0x08
UDP_TYPE_MICROP2_RESIDUAL = 0x09
UDP_TYPE_CAMERA_STATUS = 0x0A
UDP_TYPE_CHANGE_EVENT = 0x0B


# === Optical enums ===
SHUTTER_MODE = {
    0: "OFF", 1: "FIX", 3: "SyncScan(s)", 4: "HALF",
    5: "SyncScan(d)", 7: "A.SHTR", 8: "STATIC",
}

GAMMA = {
    0: "HD", 1: "SD", 2: "FILMLIKE1", 3: "FILMLIKE2", 4: "FILMLIKE3",
    5: "FILMREC", 6: "DFLT", 7: "VIDEOREC", 8: "CINELIKED", 9: "CINELIKEV",
    10: "STILL", 11: "HLG", 12: "V255570L1", 13: "V504580L1", 14: "VIDEO",
}

ATW = {0: "Invalid", 1: "Valid", 2: "ValidLock"}
COLORTEMP_STATE = {0: "Under", 1: "Over", 2: "Correct"}
WB_CHANNEL_R = {0: "PRE", 1: "A", 2: "B"}


# === Camera model → MyName 對照（Elian 解出） ===
MYNAME_MAP = {
    "HC-X2": "RC_SemiProApp_iOS",
    "HC-X20": "RC_SemiProApp_iOS",
    "AG-CX10": "RC_AllianceApp",
    "CX350": "RC_AllianceApp",
    "EVA1": "RC_AllianceApp",
}
DEFAULT_MYNAME = "RC_SemiProApp_iOS"


class HCROPClient:
    # 2026-05-05 實測 13 個 quantum 點（廣角端 1/3 stop 刻度）
    IRIS_QUANTUM_TABLE = [
        (2970, "F1.8"), (3169, "F2.0"), (3531, "F2.2"),
        (4000, "F2.5"), (4526, "F2.8"), (4970, "F3.2"),
        (5531, "F3.5"), (6000, "F4.0"), (6526, "F4.5"),
        (6918, "F5.0"), (7500, "F5.6"), (8000, "F6.3"),
        (8174, "Closed"),
    ]

    def __init__(self, ip, username, password, port=DEFAULT_PORT,
                 udp_poll_interval=DEFAULT_UDP_POLL, auto_reconnect=True,
                 external_udp=False):
        self.ip = ip
        self.username = username
        self.password = password
        self.port = port
        self.udp_poll_interval = udp_poll_interval
        self.auto_reconnect = auto_reconnect
        # 2026-05-08: external_udp=True 時跳過自己開 UDP socket，
        # 改由 CameraFleet 開一個 shared listener 並透過 feed_udp_packet() 餵包進來。
        # 解決 macOS SO_REUSEPORT load-balance 在多機共用 49153 時的 packet 丟失。
        self.external_udp = external_udp

        self.sock = None
        self.session_id = None
        self.realm = None
        self.ha1 = None
        self.auth_token = None        # ← 新：handshake 後重用
        self.device_info_raw = None
        self.device_info = {}         # parsed: model, serial, version, udp_port
        self.udp_port = None

        # UDP listener
        self.udp_sock = None
        self._udp_thread = None
        self._udp_running = False

        # Cached state from UDP push
        self._state_lock = threading.Lock()
        self.optical_state = {}       # type 0x06
        self.camera_state = {}        # type 0x0A
        self.last_udp_ts = 0

        # Event log (UDP type 0x00) — capped recent events for caller to consume
        self.events = deque(maxlen=50)  # list of {ts, subtype_code, name, data}
        self.recording = False           # 從 0x00/0x01 event 推論
        self.last_event_ts = 0
        # 2026-05-08: timecode (UDP type 0x01) + media status (TCP query)
        self.last_timecode = None        # "HH:MM:SS:FF" or None
        self.last_timecode_raw = None    # tuple of (b4,b5,b6,b7) for debug
        self.last_media_raw = None       # hex string from $MedSt:?

        # TCP send lock（avoid concurrent send across threads — fleet 已有 lock 但此處再保險）
        self._tcp_lock = threading.Lock()

        # Reconnect coordination
        self._connected = False

    # ============ Public API ============

    def connect(self):
        """Single-handshake connect。回傳 True if success."""
        self._open_tcp()
        self._do_handshake()
        self._start_udp()
        self._connected = True
        return True

    def disconnect(self):
        """Graceful disconnect: send $Connect:=Off + close UDP + close TCP."""
        self._connected = False
        self._stop_udp()
        if self.sock:
            try:
                self._send_cam_ctl("$Connect:=Off")
                # 不等回應，直接關
            except Exception:
                pass
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        self.session_id = None
        self.auth_token = None

    def is_connected(self):
        return self._connected and self.sock is not None and self.session_id is not None

    def cam_ctl(self, cmd):
        """送單一 CamCtl 指令。auth_token + session_id 都重用，1 round-trip。"""
        return self._send_cam_ctl(cmd)

    def cam_ctl_batch(self, *cmds):
        """同 packet 多個 CamCtl。1 個 round-trip 設多個值。"""
        ctls = "".join(f"<CamCtl>{c}</CamCtl>" for c in cmds)
        return self._send_xml_with_session(ctls)

    def keep_alive(self):
        return self.cam_ctl("$KpAlive:?")

    # ============ Cached UDP state ============

    def get_full_state(self):
        """回傳最新 UDP push 解出的 merged state（optical + camera）。
        若 UDP 還沒 push 過，回傳空 dict。"""
        with self._state_lock:
            merged = dict(self.optical_state)
            merged.update(self.camera_state)
            merged["_udp_age"] = time.time() - self.last_udp_ts if self.last_udp_ts else None
            return merged

    # ============ Camera control wrappers ============

    # --- WB / Color ---

    def trigger_awb(self):
        """執行 Auto White Balance（spec 確認 :Act 是執行 trigger，:? 只是查狀態）"""
        return self.cam_ctl("$Awb:Act")

    def query_awb_status(self):
        """查 AWB 當前狀態（執行中 / 完成 / 失敗）"""
        return self.cam_ctl("$Awb:?")

    def trigger_abb(self):
        """執行 Auto Black Balance（鏡頭蓋上 → 執行）"""
        return self.cam_ctl("$Abb:Act")

    def query_abb_status(self):
        return self.cam_ctl("$Abb:?")

    def set_wb_preset(self, preset):
        """preset: 'A'/'B'/'Preset'/'PRESET'/'ATW'/'VAR'/'P2400K'/.../'P10000K'/'Tungsten'/'Daylight'/'Cloudy'"""
        return self.cam_ctl(f"$WBalSel:={preset}")

    def set_wb_color_temp(self, kelvin):
        """設色溫到最接近的 11 個 K 預設值"""
        presets = [2400, 2800, 3000, 3200, 3700, 4300, 5000, 5600, 6300, 7500, 10000]
        nearest = min(presets, key=lambda k: abs(k - kelvin))
        return self.cam_ctl(f"$WBalSel:=P{nearest}K")

    def set_wb_atw(self):
        return self.cam_ctl("$WBalSel:=ATW")

    def get_wb_mode(self):
        """回傳當前 WB mode（A/B/Preset/ATW/VAR/P5600K 等）— 優先用 UDP cache"""
        with self._state_lock:
            ch = self.camera_state.get("wb_channel")  # PRE/A/B
            if ch in ("A", "B"):
                return ch
        r = self.cam_ctl("$WBalSel:?")
        m = re.search(r"\$WBalSel:s([^<\s]+)", r)
        return m.group(1) if m else None

    def _ensure_wb_for_gain_set(self, auto_switch=True):
        """R/B Gain set 前置條件 — WB 必須是 Ach/Bch，不能是 Preset/PRE/ATW。
        這是 spec 確認的限制（CX350 PTZ Protocol §4.2.6.1）：Preset 模式 server 回 400。
        bitfocus issue #27 沒處理這個導致 R/B Gain HC-X2 失敗。

        auto_switch=True：如果在 Preset/ATW，自動切到 Ach
        auto_switch=False：raise WBModeError"""
        mode = self.get_wb_mode()
        if mode in ("A", "B"):
            return mode
        # Preset / PRE / ATW / VAR / P*K — 都不接受 gain set
        if auto_switch:
            self.set_wb_preset("A")
            return "A"
        raise RuntimeError(f"R/B Gain set 失敗：WB mode={mode}，需要 Ach 或 Bch")

    # --- Gain / Pedestal ---

    def get_red_gain(self):
        # 優先用 UDP cache（更新更快）
        with self._state_lock:
            v = self.camera_state.get("red_gain")
            if v is not None:
                return v
        r = self.cam_ctl("$RGain:?")
        m = re.search(r"\$RGain:s(-?\d+)", r)
        return int(m.group(1)) if m else None

    def set_red_gain(self, value, ensure_wb=True):
        """Set Red Gain。
        ensure_wb=True：自動 query WB mode，若是 Preset/ATW 自動切 Ach（避免 server 400）
        ensure_wb=False：直接送，由 caller 自己保證 WB mode"""
        if ensure_wb:
            self._ensure_wb_for_gain_set(auto_switch=True)
        value = max(-200, min(200, int(value)))
        return self.cam_ctl(f"$RGain:={value}")

    def change_red_gain(self, delta, ensure_wb=True):
        """Step 寫法（Elian 用法）"""
        if ensure_wb:
            self._ensure_wb_for_gain_set(auto_switch=True)
        return self.cam_ctl(f"$RGain:{self._signed(int(delta))}")

    def get_blue_gain(self):
        with self._state_lock:
            v = self.camera_state.get("blue_gain")
            if v is not None:
                return v
        r = self.cam_ctl("$BGain:?")
        m = re.search(r"\$BGain:s(-?\d+)", r)
        return int(m.group(1)) if m else None

    def set_blue_gain(self, value, ensure_wb=True):
        if ensure_wb:
            self._ensure_wb_for_gain_set(auto_switch=True)
        value = max(-200, min(200, int(value)))
        return self.cam_ctl(f"$BGain:={value}")

    def change_blue_gain(self, delta, ensure_wb=True):
        if ensure_wb:
            self._ensure_wb_for_gain_set(auto_switch=True)
        return self.cam_ctl(f"$BGain:{self._signed(int(delta))}")

    def set_master_pedestal(self, value):
        value = max(-200, min(200, int(value)))
        return self.cam_ctl(f"$MPed:={value}")

    def set_pedestal(self, color, value):
        """color: 'R'/'G'/'B'   value: -100~100"""
        assert color in ("R", "G", "B")
        value = max(-100, min(100, int(value)))
        return self.cam_ctl(f"${color}Ped:={value}")

    def change_pedestal(self, color, delta):
        """Step（Elian 用法）"""
        assert color in ("R", "G", "B", "M")  # M for master
        return self.cam_ctl(f"${color}Ped:{self._signed(int(delta))}")

    # --- Iris / Gain (master) / Shutter ---

    def get_iris(self):
        with self._state_lock:
            v = self.camera_state.get("iris_ctrl")
            if v is not None:
                return v
        r = self.cam_ctl("$Irs:?")
        m = re.search(r"\$Irs:s(\d+)", r)
        return int(m.group(1)) if m else None

    def set_iris(self, internal_value):
        """internal_value: 2970~8174。server 自動量化到最近 quantum。"""
        internal_value = max(2970, min(8174, int(internal_value)))
        return self.cam_ctl(f"$Irs:={internal_value}")

    def set_iris_fstop_index(self, idx):
        """idx 0~12 對應 IRIS_QUANTUM_TABLE（廣角端，望遠端 F-stop 對應不同）"""
        idx = max(0, min(len(self.IRIS_QUANTUM_TABLE) - 1, int(idx)))
        v, _ = self.IRIS_QUANTUM_TABLE[idx]
        return self.cam_ctl(f"$Irs:={v}")

    def set_iris_stops_from_open(self, stops):
        """stops: 0=open(F1.8), -1=F2.5, -2=F3.5, -3=F5.0"""
        idx = max(0, min(12, int(round(-stops * 3))))
        return self.set_iris_fstop_index(idx)

    def set_auto_iris(self, on):
        return self.cam_ctl(f"$AIrsSw:={'On' if on else 'Off'}")

    def gain_step(self, delta):
        """Master Gain step (±1 / ±5)"""
        delta = int(delta)
        if delta not in (1, -1, 5, -5):
            delta = max(-5, min(5, delta))
            if delta == 0: return None
            if abs(delta) >= 3: delta = 5 if delta > 0 else -5
            else: delta = 1 if delta > 0 else -1
        return self.cam_ctl(f"$MGain:{self._signed(delta)}")

    def shutter_step(self, delta):
        """Shutter step (±1 / ±3)。FIX/SLOW 模式都 work。"""
        delta = int(delta)
        if delta not in (1, -1, 3, -3):
            delta = max(-3, min(3, delta))
            if delta == 0: return None
            if abs(delta) >= 2: delta = 3 if delta > 0 else -3
            else: delta = 1 if delta > 0 else -1
        return self.cam_ctl(f"$ShtFix:{self._signed(delta)}")

    def set_shutter_mode(self, mode):
        """mode: 'FIX'/'OFF'/'VAR'/'SLOW'/'SHQ'/'SyncScan'/'AUTO'（case-sensitive）"""
        return self.cam_ctl(f"$ShtSel:={mode}")

    def set_knee(self, mode):
        """mode: 'Auto'/'Manual'/'Off'"""
        return self.cam_ctl(f"$KneeSel:={mode}")

    # --- Focus / Zoom ---

    def set_auto_focus(self, on):
        return self.cam_ctl(f"$AFcSw:={'On' if on else 'Off'}")

    def set_focus_speed(self, value):
        """value: -6~6（負=近, 正=遠, 0=停）— 修正 v1 多 + 號"""
        value = max(-6, min(6, int(value)))
        return self.cam_ctl(f"$FcSpd:={value}")

    def set_zoom_speed(self, value):
        """value: -8~8（負=W, 正=T, 0=停）— 修正 v1 多 + 號"""
        value = max(-8, min(8, int(value)))
        return self.cam_ctl(f"$ZmSpd:={value}")

    def focus_step(self, delta):
        """單步進（補 Spd 連續）。delta: ±1"""
        d = 1 if int(delta) > 0 else -1
        return self.cam_ctl(f"$FcStep:{self._signed(d)}")

    def zoom_step(self, delta):
        """單步進。delta: ±1"""
        d = 1 if int(delta) > 0 else -1
        return self.cam_ctl(f"$ZmStep:{self._signed(d)}")

    def set_iazoom(self, on):
        return self.cam_ctl(f"$IAZoomSw:={'On' if on else 'Off'}")

    # --- Green Gain（spec 確認支援，HC-X2 待實機測，bitfocus#17 點名缺）---

    def get_green_gain(self):
        with self._state_lock:
            v = self.camera_state.get("green_pedestal")  # UDP 暫無 g_gain field（只有 pedestal）
            # spec 沒明確說 g_gain 有 UDP push，先 fallback TCP query
        r = self.cam_ctl("$GGain:?")
        m = re.search(r"\$GGain:s(-?\d+)", r)
        return int(m.group(1)) if m else None

    def set_green_gain(self, value, ensure_wb=True):
        if ensure_wb:
            self._ensure_wb_for_gain_set(auto_switch=True)
        value = max(-200, min(200, int(value)))
        return self.cam_ctl(f"$GGain:={value}")

    # --- Gamma Mode（4 機色調統一關鍵）---

    GAMMA_MODES = (
        # HC-X2 / X20 推測支援的（spec 列了多種，得實機探）
        "HD", "SD", "FILMLIKE1", "FILMLIKE2", "FILMLIKE3", "FILMREC",
        "VIDEO", "VIDEOREC", "CINELIKED", "CINELIKEV", "STILL", "HLG",
        # CX350 系
        "V-Log", "V-709", "V-406060", "V-452080", "V-452080L",
        "VIDEO45", "VIDEO50", "BCGAM",
    )

    def set_gamma_mode(self, mode):
        """mode 例：'HLG' / 'V-Log' / 'FILMLIKE1' / 'VIDEO'。
        哪些 mode 在 HC-X2 上 work 要實機探（spec 沒列 HC-X2）"""
        return self.cam_ctl(f"$GamMode:={mode}")

    def query_gamma_mode(self):
        r = self.cam_ctl("$GamMode:?")
        m = re.search(r"\$GamMode:s([^<\s]+)", r)
        return m.group(1) if m else None

    def gamma_step(self, delta):
        """Gamma mode 相對切換（+1 / -1 在 enum 裡跳）"""
        d = 1 if int(delta) > 0 else -1
        return self.cam_ctl(f"$GamMode:{self._signed(d)}")

    # --- Variable Frame Rate（slow-mo / over-cranking）---

    def set_vfr(self, on):
        """VFR 開關"""
        return self.cam_ctl(f"$Vfr:={'On' if on else 'Off'}")

    def toggle_vfr(self):
        return self.cam_ctl("$Vfr:=OnOff")

    def frame_rate_step(self, delta):
        """VFR 幀率 step（依 system 不同範圍 1-60 / 1-120 fps）"""
        d = 1 if int(delta) > 0 else -1
        return self.cam_ctl(f"$FrameRate:{self._signed(d)}")

    def query_frame_rate(self):
        r = self.cam_ctl("$FrameRate:?")
        m = re.search(r"\$FrameRate:s(\d+)", r)
        return int(m.group(1)) if m else None

    # --- USER 鍵虛擬按鍵（HC-X2 機身有 USER1-9）---

    def press_user_main(self):
        """模擬按 USER MAIN 鍵"""
        return self.cam_ctl("$UserMainSw:=On")

    def press_user_sw(self, n):
        """模擬按 USER 1..9 鍵"""
        n = int(n)
        if not (1 <= n <= 9):
            raise ValueError(f"USER SW {n} 不存在 (1-9)")
        return self.cam_ctl(f"$UserSw{n}:=On")

    # --- Call indicator（直播 on-air 提示）---

    def set_call(self, on):
        return self.cam_ctl(f"$Call:={'On' if on else 'Off'}")

    def query_call(self):
        r = self.cam_ctl("$Call:?")
        return "On" if "$Call:sOn" in r else "Off"

    # --- Alarm（警告通知）---

    def query_alarm(self):
        """回傳 (state, blink_freq) — state ='On'/'Off'，blink_freq 是 sOn 後面的數字（None 若無）"""
        r = self.cam_ctl("$Alarm:?")
        m = re.search(r"\$Alarm:s(On|Off)(\d*)", r)
        if not m:
            return None, None
        state = m.group(1)
        freq = int(m.group(2)) if m.group(2) else None
        return state, freq

    # --- Sync Scan shutter（拍 LCD 螢幕去 banding）---

    def shutter_sync_step(self, delta):
        """SyncScan 模式下 step 調整"""
        d = int(delta)
        if d == 0: return None
        return self.cam_ctl(f"$ShtSync:{self._signed(d)}")

    # --- Camera firmware version ---

    def query_camera_version(self):
        r = self.cam_ctl("$CamSftVer:?")
        m = re.search(r"\$CamSftVer:s([^<\s]+)", r)
        return m.group(1) if m else None

    # --- OSD Char query（除了原本 set_char）---

    def query_char(self):
        r = self.cam_ctl("$Char:?")
        return "On" if "$Char:sOn" in r else "Off"

    # --- Audio levels（直播音控）---

    def set_audio_volume(self, ch, value):
        """ch: 1-4，value: 0-100"""
        ch = int(ch)
        if not (1 <= ch <= 4): raise ValueError(f"audio ch {ch} (1-4)")
        value = max(0, min(100, int(value)))
        return self.cam_ctl(f"$ACh{ch}Vol:={value}")

    def get_audio_volume(self, ch):
        ch = int(ch)
        r = self.cam_ctl(f"$ACh{ch}Vol:?")
        m = re.search(rf"\$ACh{ch}Vol:s(\d+)", r)
        return int(m.group(1)) if m else None

    def set_audio_level(self, ch, mode):
        """mode: 'AUTO' / 'MANUAL'"""
        return self.cam_ctl(f"$ACh{ch}Lv:={mode}")

    def set_audio_limiter(self, ch, on):
        return self.cam_ctl(f"$ACh{ch}Limit:={'On' if on else 'Off'}")

    # --- LiveView UDP MJPEG（2026-05-08 從 HC-ROP iPad App 逆向解出）---
    # 相機收到 start_liveview 命令後會 push UDP MJPEG 到 client_ip:port，
    # 每個 datagram = 32-byte header + 標準 JPEG (FFD8 SOI ... FFD9 EOI)，
    # ~30fps，每 frame ~30KB，端到端延遲 ~30-50ms（vs RTSP+ffmpeg ~200-400ms）。

    def start_liveview(self, port=5100):
        """請相機開始推 MJPEG video stream 到 <client_ip>:<port> (UDP)."""
        return self._send_xml_with_session(
            f'<DeckCtl Type="start_liveview"><Port>{int(port)}</Port></DeckCtl>'
        )

    def stop_liveview(self):
        """停止 video stream push."""
        return self._send_xml_with_session('<DeckCtl Type="stop_liveview"></DeckCtl>')

    # --- Recording: playback ops（補錄影 OP）---

    def rec_play(self):
        return self.cam_ctl("$MedOpePlay:t")

    def rec_stop(self):
        return self.cam_ctl("$MedOpeStop:t")

    def rec_ff(self):
        return self.cam_ctl("$MedOpeFf:t")

    def rec_rew(self):
        return self.cam_ctl("$MedOpeRew:t")

    def rec_loop_toggle(self):
        return self.cam_ctl("$MedOpeRecLp:t")

    def query_media_status(self):
        """回傳 hex code: STOP=0x00 / EJECT=0x10 / LOAD=0x11 / REW=0x20 / FF=0x30 / PLAY=0x80 / STILL=0x90 / ASM_REC=0xA2 / REC_PAUSE=0xB0 / AUTO_OFF=0xF0 / POWER_OFF=0xF1 / UNKNOWN=0xFF"""
        r = self.cam_ctl("$MedSt:?")
        m = re.search(r"\$MedSt:s([0-9A-Fa-f]+)", r)
        return m.group(1) if m else None

    # --- Tally（直播必備）---

    def set_tally(self, color, on):
        """color: 'R'(red, on-air) 或 'G'(green, preview)"""
        assert color in ("R", "G")
        return self.cam_ctl(f"${color}TlySw:={'On' if on else 'Off'}")

    # --- Menu / OSD ---

    def set_menu(self, on):
        return self.cam_ctl(f"$Menu:={'On' if on else 'Off'}")

    def toggle_menu(self):
        return self.cam_ctl("$Menu:=OnOff")

    def menu_nav(self, direction):
        """direction: 'up'/'down'/'left'/'right'/'set'/'back'"""
        m = {"up": "Up", "down": "Dwn", "left": "Lft", "right": "Rgt",
             "set": "Set", "back": "Bak", "exit": "Bak"}
        if direction.lower() not in m:
            raise ValueError(f"unknown menu direction: {direction}")
        return self.cam_ctl(f"$Menu{m[direction.lower()]}:t")

    def set_disp_out(self, output, on):
        """output: 1 or 2 (HDMI/SDI overlay)"""
        assert output in (1, 2)
        return self.cam_ctl(f"$DispOut{output}:={'On' if on else 'Off'}")

    def toggle_disp_out(self, output):
        assert output in (1, 2)
        return self.cam_ctl(f"$DispOut{output}:=OnOff")

    def set_color_bars(self, on):
        return self.cam_ctl(f"$BarSw:={'On' if on else 'Off'}")

    # --- ND Filter（HC-X2 是機械輪 — query 才 work，set 不可能 work）---

    ND_FILTER_LABELS = {0: "CLR", 1: "1/4", 2: "1/16", 3: "1/64"}  # 推測，實機驗證

    def query_nd_filter(self):
        """Query 機械 ND 輪的當前位置。HC-X2 是 body switch 機械式，沒有電動 ND。
        回傳 (raw_value, label) 或 (None, None) 若 query 失敗或不支援。
        spec response: 0-14 valid position / 15 NG / 0x80 not supported"""
        r = self.cam_ctl("$NdFil:?")
        m = re.search(r"\$NdFil:s(\d+)", r)
        if not m:
            return None, None
        v = int(m.group(1))
        if v == 128:  # 0x80
            return None, "NotSupported"
        if v == 15:
            return v, "NG"
        return v, self.ND_FILTER_LABELS.get(v, f"pos{v}")
    # 沒有 set_nd_filter — HC-X2 機械輪不能電動切換

    def set_char(self, on):
        """OSD char display on/off"""
        return self.cam_ctl(f"$Char:={'On' if on else 'Off'}")

    # --- Recording ---

    def rec_toggle(self):
        return self.cam_ctl("$MedOpeRecSs:t")

    def rec_check(self):
        return self.cam_ctl("$MedOpeRecChk:t")

    # ============ Internal: TCP ============

    def _open_tcp(self):
        if self.sock:
            try: self.sock.close()
            except Exception: pass
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(CONNECT_TIMEOUT)
        self.sock.connect((self.ip, self.port))

    def _do_handshake(self):
        # 1. Login → 拿 Realm + Nonce
        nonce = self._login_and_get_nonce()
        self.ha1 = hashlib.md5(
            f"{self.username}:{self.realm}:{self.password}".encode()
        ).hexdigest()
        self.auth_token = hashlib.md5(f"{self.ha1}:{nonce}".encode()).hexdigest()

        # 2. Query env → 拿 device info + UDP port
        self._send_raw(f'<P2Control><Auth>{self.auth_token}</Auth><Query Type="env"/></P2Control>')
        env_resp = self._recv()
        self.device_info_raw = env_resp
        self._parse_device_info(env_resp)

        # 3. Connect:=On + MyName → 拿 SessionID（auth_token 重用）
        myname = MYNAME_MAP.get(self.device_info.get("model", ""), DEFAULT_MYNAME)
        self._send_raw(
            f'<P2Control><Auth>{self.auth_token}</Auth><SessionID></SessionID>'
            f'<CamCtl>$Connect:=On</CamCtl>'
            f'<CamCtl>$MyName:s{myname}</CamCtl></P2Control>'
        )
        resp = self._recv()
        m = re.search(r'SessionID="([^"]+)"', resp)
        if not m:
            raise RuntimeError(f"connect failed: {resp!r}")
        self.session_id = m.group(1)
        return resp

    def _login_and_get_nonce(self):
        self._send_raw(f"<P2Control><Login>{self.username}</Login></P2Control>")
        r = self._recv()
        m = re.search(r"<Realm>([^<]+)</Realm>.*?<Nonce>([^<]+)</Nonce>", r, re.S)
        if not m:
            raise RuntimeError(f"login challenge failed: {r!r}")
        self.realm = m.group(1)
        return m.group(2)

    def _parse_device_info(self, xml):
        """從 Query env response 抽 model / serial / version / UDP port"""
        info = {}
        m = re.search(r"<Version>([^<]+)</Version>", xml);          info["version"] = m.group(1) if m else None
        m = re.search(r"<ModelName>([^<]+)</ModelName>", xml);      info["model"] = m.group(1) if m else None
        m = re.search(r"<SerialNo\.>([^<]+)</SerialNo\.>", xml);    info["serial"] = m.group(1) if m else None
        m = re.search(r"<Manufacturer>([^<]+)</Manufacturer>", xml);info["manufacturer"] = m.group(1) if m else None
        m = re.search(r"<RTInfo>.*?<Port>(\d+)</Port>.*?</RTInfo>", xml, re.S)
        info["udp_port"] = int(m.group(1)) if m else 49153
        self.device_info = info
        self.udp_port = info["udp_port"]

    def _send_xml_with_session(self, inner_xml):
        """送已建立 session 後的 XML（重用 auth_token + session_id）"""
        if not self.auth_token or not self.session_id:
            if self.auto_reconnect:
                self._try_reconnect()
            else:
                raise RuntimeError("not connected")
        xml = (f'<P2Control><Auth>{self.auth_token}</Auth>'
               f'<SessionID>{self.session_id}</SessionID>{inner_xml}</P2Control>')
        try:
            self._send_raw(xml)
            return self._recv()
        except (socket.error, OSError, RuntimeError) as e:
            if self.auto_reconnect:
                self._try_reconnect()
                self._send_raw(xml)
                return self._recv()
            raise

    def _send_cam_ctl(self, cmd):
        return self._send_xml_with_session(f"<CamCtl>{cmd}</CamCtl>")

    def _try_reconnect(self):
        """嘗試重新 handshake（保留同一 socket 不行就重開）"""
        try:
            self.disconnect()
        except Exception:
            pass
        self._open_tcp()
        self._do_handshake()
        self._start_udp()
        self._connected = True

    def _send_raw(self, xml):
        with self._tcp_lock:
            if not self.sock:
                raise RuntimeError("socket not open")
            self.sock.sendall(xml.encode("utf-8"))

    def _recv(self):
        if not self.sock:
            return ""
        self.sock.settimeout(RECV_TIMEOUT)
        chunks = []
        try:
            d = self.sock.recv(RECV_BUF)
            if d:
                chunks.append(d)
        except socket.timeout:
            return ""
        self.sock.settimeout(0.05)
        try:
            while True:
                d = self.sock.recv(RECV_BUF)
                if not d:
                    break
                chunks.append(d)
        except socket.timeout:
            pass
        return b"".join(chunks).decode("utf-8", errors="replace")

    # ============ Internal: UDP telemetry ============

    def feed_udp_packet(self, data):
        """外部 UDP listener (CameraFleet shared listener) 餵 packet 進來。
        external_udp=True 時 fleet 用這個分發 src-IP-match 的包到對應 client。"""
        if not data:
            return
        try:
            self._handle_udp_packet(data)
        except Exception:
            pass

    def _start_udp(self):
        # 2026-05-08 修：相機推 telemetry 到固定 port (預設 49153)，不是回到 client src port。
        # 多機共存用 SO_REUSEADDR + SO_REUSEPORT，並在 _udp_loop 用 src IP 過濾。
        if self.external_udp:
            return  # fleet 模式：fleet 統一管 UDP listener
        if self._udp_running:
            return
        try:
            self.udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                self.udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except (AttributeError, OSError):
                pass
            self.udp_sock.bind(("", self.udp_port or 49153))
            self.udp_sock.settimeout(1.0)
            self._udp_running = True
            self._udp_thread = threading.Thread(target=self._udp_loop, daemon=True)
            self._udp_thread.start()
            # 立即送一次 poll 啟動 telemetry stream
            self._udp_poll_once()
        except Exception as e:
            self._udp_running = False
            self.udp_sock = None

    def _stop_udp(self):
        self._udp_running = False
        if self.udp_sock:
            try: self.udp_sock.close()
            except Exception: pass
            self.udp_sock = None
        if self._udp_thread:
            self._udp_thread.join(timeout=1.5)
            self._udp_thread = None

    def _udp_poll_once(self):
        """送 3-byte 心跳維持 telemetry stream"""
        if not self.udp_sock or not self.udp_port:
            return
        try:
            self.udp_sock.sendto(bytes([0xff, 0x01, 0xff]), (self.ip, self.udp_port))
        except Exception:
            pass

    def _udp_loop(self):
        last_poll = time.time()
        while self._udp_running:
            # 定期 poll
            if time.time() - last_poll >= self.udp_poll_interval:
                self._udp_poll_once()
                last_poll = time.time()

            # Recv
            try:
                data, addr = self.udp_sock.recvfrom(2048)
            except socket.timeout:
                continue
            except Exception:
                break

            # 過濾：只處理對應相機的封包
            if addr[0] != self.ip:
                continue
            if len(data) < 1:
                continue

            try:
                self._handle_udp_packet(data)
            except Exception:
                pass  # decode 錯誤不打斷 loop

    def _handle_udp_packet(self, data):
        t = data[0]
        # 2026-05-08: 存最後一個 packet 給 reverse-engineering（每個 type 一份）
        if not hasattr(self, "last_udp_by_type"):
            self.last_udp_by_type = {}
        self.last_udp_by_type[t] = bytes(data)
        if t == UDP_TYPE_OPTICAL_SETTING:
            self._decode_optical_setting(data)
        elif t == UDP_TYPE_CAMERA_STATUS:
            self._decode_camera_status(data)
        elif t == UDP_TYPE_EVENT:
            self._decode_event(data)
        elif t == UDP_TYPE_TIMECODE:
            self._decode_timecode(data)
        elif t == UDP_TYPE_MICROP2_RESIDUAL:
            self._decode_microp2_residual(data)
        # 其他 type 暫不解（Audio / Power 等）

    def _decode_microp2_residual(self, data):
        """Type 0x09: SD/microP2 卡剩餘錄影時間
        Packet 格式（2026-05-08 實證）：
            [0]=0x09 type, [1]=length, [2:4] reserved
            [4:6] LE u16 card1 capacity?, [6:8] LE u16 card1 remain (秒)
            [8]=0x41 'A' separator
            [9:11] LE u16 card2 capacity, [11:13] LE u16 card2 remain (秒)
        驗證：14129 sec / 60 = 235 min ✅（相機 LCD 顯示 235min）
        """
        if len(data) < 13:
            return
        try:
            card1_remain_sec = struct.unpack("<H", data[6:8])[0]
            card2_remain_sec = struct.unpack("<H", data[11:13])[0]
        except struct.error:
            return
        with self._state_lock:
            if not hasattr(self, "media_state"):
                self.media_state = {}
            self.media_state.update({
                "rec_remain_sec_card1": card1_remain_sec,
                "rec_remain_sec_card2": card2_remain_sec,
                "rec_remain_sec": max(card1_remain_sec, card2_remain_sec),
            })

    def _decode_timecode(self, data):
        """UDP type 0x01 timecode — Panasonic P2Control BCD SMPTE timecode."""
        if len(data) < 8:
            return
        try:
            def bcd(b):
                return ((b >> 4) & 0x0F) * 10 + (b & 0x0F)
            # 2026-05-08 暫存 raw 4 bytes 供 debug（LCD 不一致時用 state.timecode_raw 對比）
            tc_bytes = (data[4], data[5], data[6], data[7])
            ff = bcd(data[4])
            ss = bcd(data[5])
            mm = bcd(data[6])
            hh = bcd(data[7])
            tc = f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"
        except Exception:
            return
        with self._state_lock:
            self.last_timecode = tc
            self.last_timecode_raw = tc_bytes
            self.last_udp_ts = time.time()

    # spec §7.2.2 Event subtype 對照
    EVENT_SUBTYPES = {
        0x00: "RecordingBegin",
        0x01: "RecordingEnd",
        0x02: "PlaybackBegin",
        0x03: "PlaybackEnd",
        0x04: "UpdateByCard",         # data[0] = slot no
        0x05: "UpdateByClip",         # data[0] = slot, data[1:7] = clip name ASCII
        0x06: "UpdateP2Contents",
        0x07: "UpdateCameraSetting",
    }

    def _decode_event(self, data):
        """UDP type 0x00 Event Notification — spec §7.2
        Packet 結構：[byte 0] = 0x00 (type), [byte 1] = size, [byte 2] = subtype, [byte 3+] = subtype-specific data"""
        if len(data) < 3:
            return
        subtype = data[2]
        name = self.EVENT_SUBTYPES.get(subtype, f"unknown_0x{subtype:02x}")
        extra = None

        try:
            if subtype == 0x04:  # UpdateByCard
                if len(data) >= 4:
                    extra = {"slot": data[3]}
            elif subtype == 0x05:  # UpdateByClip
                if len(data) >= 10:
                    slot = data[3]
                    clip = data[4:10].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
                    extra = {"slot": slot, "clip": clip}
        except Exception:
            pass

        now = time.time()
        evt = {
            "ts": now,
            "subtype": subtype,
            "name": name,
            "data": extra,
        }
        with self._state_lock:
            self.events.append(evt)
            self.last_event_ts = now
            # 更新 recording 狀態
            if subtype == 0x00:
                self.recording = True
            elif subtype == 0x01:
                self.recording = False

    def get_recent_events(self, n=10):
        """最近 N 個 event。回傳 list of dict，最新在最後。"""
        with self._state_lock:
            return list(self.events)[-n:]

    def is_recording(self):
        """從 0x00/0x01 event 推論的當前錄影狀態。
        注意：剛連線時 recording=False，要等第一個 event 來才準。可配合 query_media_status() 雙重確認。"""
        with self._state_lock:
            return self.recording

    @staticmethod
    def _bits(byte_val, lo, hi):
        """取 byte 的 [lo, hi] 位（含端點）"""
        v = byte_val >> lo
        mask = (1 << (hi - lo + 1)) - 1
        return v & mask

    @staticmethod
    def _buf_to_float(buf2, decimals):
        """Elian 解出的自定義 12-bit float：
        upper 4 bits = exponent (biased by 16-decimals)
        lower 12 bits = significand
        value = sig * 10^exp，再 round 到 decimals 位"""
        if len(buf2) < 2:
            return None
        n = struct.unpack(">H", buf2)[0]
        sig = n & 0xFFF
        exp = ((n & 0xF000) >> 12) - (16 - decimals)
        try:
            v = sig * (10 ** exp)
            return round(v * (10 ** decimals)) / (10 ** decimals)
        except Exception:
            return None

    def _decode_camera_status(self, data):
        """Type 0x0A: WB channel + R/B Gain + RGB Pedestal + Iris control value"""
        if len(data) < 28:
            return
        try:
            wb_ch_r = data[11]                                  # 0=PRE, 1=A, 2=B
            r_gain = struct.unpack(">h", data[12:14])[0]
            b_gain = struct.unpack(">h", data[14:16])[0]
            m_ped = struct.unpack(">h", data[16:18])[0]
            r_ped = struct.unpack(">h", data[18:20])[0]
            g_ped = struct.unpack(">h", data[20:22])[0]
            b_ped = struct.unpack(">h", data[22:24])[0]
            iris = struct.unpack(">H", data[26:28])[0]
        except struct.error:
            return

        with self._state_lock:
            self.camera_state = {
                "wb_channel_raw": wb_ch_r,
                "wb_channel": WB_CHANNEL_R.get(wb_ch_r, str(wb_ch_r)),
                "red_gain": r_gain,
                "blue_gain": b_gain,
                "master_pedestal": m_ped,
                "red_pedestal": r_ped,
                "green_pedestal": g_ped,
                "blue_pedestal": b_ped,
                "iris_ctrl": iris,
            }
            self.last_udp_ts = time.time()

    def _decode_optical_setting(self, data):
        """Type 0x06: iris/focus/zoom/gamma/ND/CC/AWB/色溫/快門/master gain/lens model/frame rate"""
        if len(data) < 63:
            return
        try:
            # iris (F-number * 10)
            iris_raw = struct.unpack(">H", data[8:10])[0]
            if iris_raw == 0:
                iris_str = "OPEN"
            elif iris_raw == 65535:
                iris_str = "CLOSE"
            else:
                iris_str = f"F{iris_raw / 10:.1f}"

            focus_m = self._buf_to_float(data[10:12], 2)
            zoom_mm = self._buf_to_float(data[12:14], 4)
            # 2026-05-08: 之前 `* 10000 / 10` 等於 *1000 造成 88000mm 之類異常值。
            # 12-bit float decimals=4 解出來已是「真實數量級」，直接當 mm 值（1 位小數）即可。
            if zoom_mm is not None:
                zoom_mm = round(zoom_mm * 10) / 10

            # Lens model: bytes 14-44, 30 chars, null-trimmed
            lens_model = data[14:44].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()

            mg_buf = data[44:46]
            sht_int = struct.unpack(">H", data[46:48])[0]
            sht_mode_raw = data[48]
            if sht_mode_raw == 6:
                sht_mode_raw = 3  # Elian's normalization
            sht_dec = data[49] if len(data) > 49 else 0

            sht_label = SHUTTER_MODE.get(sht_mode_raw, f"M{sht_mode_raw}")
            sht_unit = ""
            if sht_mode_raw == 1:                  # FixedCommonFraction
                sht_label = f"1/{sht_int}"; sht_unit = "s"
            elif sht_mode_raw == 3:                # SynchroCommonFraction
                sht_label = f"1/{sht_int}.{sht_dec}"; sht_unit = "s"
            elif sht_mode_raw == 5:                # SynchroDecimal
                sht_label = f"{sht_int}.{sht_dec}"; sht_unit = "deg"
            elif sht_mode_raw == 8:                # StaticNumerator
                sht_label = f"1/{sht_int}.{sht_dec}"; sht_unit = "s"
            elif sht_mode_raw == 0:
                sht_label = "OFF"; sht_unit = ""

            gamma_raw = data[50]
            byte5253 = struct.unpack(">H", data[52:54])[0]
            byte62 = data[62]
            byte57 = data[57]

            atw_raw = self._bits(byte5253, 14, 15)   # bit 14-15
            ct_mag = 100 if self._bits(byte62, 0, 0) == 1 else 10
            ct_val = self._bits(byte5253, 0, 11) * ct_mag
            ct_state = self._bits(byte5253, 12, 13)

            nd_mode = self._bits(byte57, 0, 0)
            nd_int = data[54]
            if nd_mode == 1:
                nd = nd_int / 100
                nd_str = f"{nd:.2f}"
            else:
                nd_str = f"1/{nd_int}" if nd_int else "OFF"

            cc_filter = data[55]
            agc = self._bits(byte57, 7, 7) == 1
            gain_unit = self._bits(byte57, 6, 6)   # 1=ISO, 0=dB
            if gain_unit == 1:
                mg_int = struct.unpack(">H", mg_buf)[0]
                mg_label = f"ISO{mg_int * 10}"
            else:
                mg_int = struct.unpack(">h", mg_buf)[0]
                mg_label = f"{mg_int}dB"

            rg_enabled = self._bits(byte57, 3, 3) == 0
            iris_unit = "F" if self._bits(byte57, 2, 2) == 1 else "T"
            frame_rate = struct.unpack(">H", data[58:60])[0]

            awb_enabled = self._bits(byte62, 2, 2) == 1
            awb_channel = "B" if self._bits(byte62, 0, 0) == 1 else "A"

        except (struct.error, IndexError):
            return

        with self._state_lock:
            self.optical_state = {
                "iris_label": iris_str,
                "iris_raw": iris_raw,
                "focus_m": focus_m,
                "zoom_mm": zoom_mm,
                "lens_model": lens_model,
                "shutter": sht_label,
                "shutter_unit": sht_unit,
                "shutter_mode": SHUTTER_MODE.get(sht_mode_raw, str(sht_mode_raw)),
                "iris_unit": iris_unit,
                "gamma": GAMMA.get(gamma_raw, str(gamma_raw)),
                "atw": ATW.get(atw_raw, str(atw_raw)),
                "awb_enabled": awb_enabled,
                "awb_channel": awb_channel,
                "color_temp": ct_val,
                "color_temp_state": COLORTEMP_STATE.get(ct_state, str(ct_state)),
                "nd": nd_str,
                "cc_filter": cc_filter,
                "auto_gain": agc,
                "master_gain": mg_label,
                "rg_gain_enabled": rg_enabled,
                "frame_rate": frame_rate,
            }
            self.last_udp_ts = time.time()

    # ============ utility ============

    @staticmethod
    def _signed(n):
        """Step 命令的 signed-string（+1 / -1，0 直接返回 0）"""
        n = int(n)
        if n > 0: return f"+{n}"
        return str(n)


# === Multi-camera example ===

def example_4cam_color_grading(cameras, deltas):
    clients = [HCROPClient(*c) for c in cameras]
    for c in clients:
        c.connect()
    for c, d in zip(clients, deltas):
        c.set_red_gain(d["r"])
        c.set_blue_gain(d["b"])
    return clients


# === CLI test ===

if __name__ == "__main__":
    import sys, json

    if len(sys.argv) < 4:
        print("Usage: python hcrop_client.py <CAMERA_IP> <USERNAME> <PASSWORD>")
        sys.exit(1)

    ip, user, pwd = sys.argv[1:4]
    cam = HCROPClient(ip, user, pwd)
    print(f"Connecting to {ip}...")
    cam.connect()
    print(f"✅ SessionID={cam.session_id}")
    print(f"   Device info: {json.dumps(cam.device_info, ensure_ascii=False)}")
    print(f"   UDP telemetry on port {cam.udp_port}")

    # 等 UDP push 進來
    time.sleep(2.0)
    print(f"\n📡 UDP State:")
    print(json.dumps(cam.get_full_state(), ensure_ascii=False, indent=2))

    print("\n--- Setting R Gain to +50 ---")
    cam.set_red_gain(50)
    time.sleep(1.0)
    print(f"R Gain (UDP cache): {cam.get_red_gain()}")

    cam.disconnect()
    print("\n✅ Disconnected")
