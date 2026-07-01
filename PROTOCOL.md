# HC-X2 P2Control 完整命令對照表

> **🎯 2026-05-06 v2 更新 — 官方 spec 已入手**
>
> Panasonic 官方協議規格書（138 頁，Rev 1.00 / 2019-04）公開可下載：
> `https://eww.pass.panasonic.co.jp/pro-av/support/content/guide/DEF/P2Protocol_and_Command.zip`（無需登入）
>
> 官方文件（協議 spec 138 頁 + 260 命令型錄 `Commands_of_CamCtl` + 各機型支援
> 矩陣 `Support_status_of_CamCtl`）都在上面那包公開 ZIP 裡，自行下載即可。本 repo
> 不轉載任何 Panasonic 版權文件，只引用公開連結。
>
> **Spec 沒列 HC-X2 / HC-X20**（2019 年寫的，HC-X2 在 2022 出）。但 Elian Terelle (`elianterelle/p2-camera-connection`) + dgatwood (`dgatwood/VISCAPTZ`) 兩個獨立實作都實測 work。
>
> 本檔之前的逆向結果（2026-05-05 從 pcap 解出）大部分都跟 spec 對得上，少數在 spec 找到更精確的答案，**已標 ✅ spec 確認** / **🆕 spec 補充**。

---

## 🚨 Round 3 重大發現（2026-05-06，從 Panasonic 官方手冊 + 韌體史）

### 兩個完全不同的 Panasonic 控制協議常被搞混

| 協議 | 端口 | 形式 | 誰用 | HC-X2 支援？ |
|---|---|---|---|---|
| **AW PTZ CGI** | 80 | HTTP `/cgi-bin/aw_cam?cmd=...` | bitfocus `companion-module-panasonic-p2` / AW-RP60 / AW-RP150 | ❌ HC-X2/X20/X1500/X2000/AG-CX10 **都不在官方支援列表**。只 AG-CX350/CX200/CX4000/UPX360/UPX900 |
| **HC-ROP P2Control**（我們在用的）| **49152 / 49153** | binary TCP+UDP+XML | HC-ROP App / Elian's lib / **本 skill** | ✅ HC-X2/X20 + HC-X1500/X2000/X1200/X1600/X1800/X2100 + AG-CX7/8/10/18/20 |

**bitfocus issue #27「R/B Gain HC-X2 失敗」根本原因**：他們用錯協議。HC-X2 沒實作 AW PTZ CGI port 80。**我們走 49152 P2Control 是對的路**。

### R/B Gain WB-mode 前置條件 ⚠️

CX350/CX4000 PTZ Control Protocol Rev 3.00 (2022-01-25) §4.2.6.1 明寫：
> "If the WB setting is PRESET, this command returns 400 responses."

`OSJ:4B`/`OSJ:4C` (R/B Gain) **只在 WB = Ach 或 Bch 時 work**。HC-ROP App 內部會自動先切 WB mode；bitfocus 沒做。

→ **我們的 client 在 set R/B Gain 之前要先 query `$WBalSel:?`，如果是 ATW/Preset/PRE，先切到 Ach 或 Bch。**

### TCP / UDP 端口關係 ✅ 官方手冊確認

OI 0038.html `[NETWORK] > [IP REMOTE] > [HC ROP PORT]` 說明：
> **TCP port = 設定值**
> **UDP port = 設定值 + 1**

預設 49152 → TCP 49152、UDP 49153。改 port 後**必須 DISABLE+重新 ENABLE 或重啟相機**才生效。

### NETWORK menu 規格 ✅ 官方手冊確認

| 項目 | 規格 |
|---|---|
| HC ROP 預設 port | 49152 |
| 帳號數上限 | **10 個** |
| 用戶名長度 | ≤ 31 字 |
| **密碼長度** | **8-15 字**（嚴格範圍）|
| IP REMOTE 模式 | 只 `ENABLE` / `DISABLE`（**沒有 `ENABLE(HOLD)` — AG-CX350 才有**）|
| 改 port 不能用 | 80（保留給 HTTP）/ 重複其他 menu 設定的 port |

### HC-ROP App 自身的限制 ⚠️ 官方原文

> "HC-ROP supports listing and switching among up to **8 cameras**, but **does not support simultaneous/synchronous control of multiple cameras**. Camera switching takes several seconds."

→ **官方 HC-ROP 不支援多機同步控制 — 我們的 4 機 fleet 是真正的 niche 價值。**

連線中相機端 limitation：
- `<THUMBNAIL>` 鍵被鎖、playback 鎖
- 錄影可從相機本機或 App 任一端啟動

### HC-X2 / HC-X20 韌體版本史

| 版本 | 日期 | 重點（網路/控制相關標記）|
|---|---|---|
| 1.0 | 2022-09 出貨 | 初版 |
| **1.1** | **2023-05-09** | MP4 super-slow / VFR / Dual codec / WB Ach/Bch/Preset 鍵指派 / face detect / one-push auto iris / OIS。**完全沒提 HC-ROP / 網路控制 / R-B Gain 修復** |
| ~~1.2~~ | — | **跳過**（HC-X2000 才有 1.2）|
| **1.3** | **2025-02-26**（最新）| ⭐ **「HC-ROP Live View 支援」**（要 HC-ROP App 1.3+）/ ECO 修復 / 音訊低噪修復 / SD 卡偵測修復 |

**從來沒有任何韌體更新明確提到修 R/B Gain、Tally、多機、session 相關 bug**。HC-ROP 唯一更新是 1.3 加 Live View 顯示。

韌體下載：`https://av.jpn.support.panasonic.com/support/global/cs/e_cam/download/x20/index.html`

### ND Filter（再次確認）

OI 0053.html / 0046.html：
- 機身物理切換桿 `<ND FILTER>`
- 4 段：**`CLR` / `1/4` / `1/16` / `1/64`**（**注意官方標 `CLR` 不是 `OFF`**）
- 有電子位置 sensor（依據：相機顯示 5 秒「建議 ND 不對」閃爍 → 韌體知道目前位置）
- **IR 模式下停用**
- → `$NdFil:?` query 應該 work；`$NdFil:=N` set 不可能 work（無馬達）

HC-X20 同 ND 機制。AG-X2 / AG-X20（廣播 SDI 變體）也用同樣 `<ND FILTER>` 開關 + 同 NETWORK menu。

### P2Control spec 自 2019 後沒更新

PASS portal 上 `P2_Device_Control_Protocol_&_Command.pdf` 還是 Apr 2019 Rev 1.00。**HC-X2 / X20 是 2022 後才出**，不在這份 spec 的支援機型表內 — 命令在 HC-X2 上能不能 work 都得實測。

CX350/CX4000 的 PTZ 協議（**不同協議**，HTTP CGI port 80）有獨立版本史，最新 Rev 3.00 (2022-01-25)：加了 QSE:77 / view.cgi / get_state / set_rtmp_param / set_srt_info。

---

所有命令格式：`$<COMMAND>:<VALUE>`，包在 `<P2Control><CamCtl>...</CamCtl></P2Control>` 裡送 TCP 49152。

## Suffix 約定

| Suffix | 意義 | 例 |
|---|---|---|
| `?` | 查詢當前值 | `$Irs:?` → `$Irs:s4000` |
| `c` | 查詢當前值 / 範圍（continuous control 命令） | `$ZmSpd:c` → `$ZmSpd:i-8,8` |
| `s<value>` | server 回應的字串 state（client 不主動送） | `$Awb:sOk` |
| `=<value>` | **client 設定值**（最常用）| `$Irs:=4000` / `$AIrsSw:=Off` |
| `i<min>,<max>` | server 推範圍 info | `$RGain:i-200,200` |
| `+N` / `-N` | step 步進（相對調整） | `$MGain:+1` / `$ShtFix:-3` |
| `!` | 觸發動作 / 不支援錯誤 marker | `$AutoClock:!` |
| `#` | 動作執行 ack | `$Sharp:#` / `$MGain:#` |
| `t` | trigger | `$MedOpeRecSs:t` |

---

## 🎨 White Balance / Color（AI 校色核心）

| Command | Query | Set | 範圍 | 用途 |
|---|---|---|---|---|
| **`$Awb`** | `$Awb:?` | (觸發 only) | `sOk` | Auto White Balance 觸發 |
| **`$WBalSel`** | `$WBalSel:?` | `$WBalSel:=<value>` | 詳見下表 | WB Preset 選擇 |
| **`$RGain`** | `$RGain:?` | `$RGain:=N` | -200 ~ 200 | **Red Gain（AI 校色關鍵）** |
| **`$BGain`** | `$BGain:?` | `$BGain:=N` | -200 ~ 200 | **Blue Gain（AI 校色關鍵）** |
| `$MPed` | `$MPed:?` | `$MPed:=N` | -200 ~ 200 | Master Pedestal（黑階） |
| `$RPed` | `$RPed:?` | `$RPed:=N` | -100 ~ 100 | Red Pedestal |
| `$GPed` | `$GPed:?` | `$GPed:=N` | -100 ~ 100 | Green Pedestal |
| `$BPed` | `$BPed:?` | `$BPed:=N` | -100 ~ 100 | Blue Pedestal |

### `$WBalSel` 完整選項清單（2026-05-05 探測 15 個 work）

| Value | 用途 |
|---|---|
| `A` / `B` | User preset A / B（自定義 WB） |
| `Preset` / `PRESET` | Preset mode（用內建色溫） |
| **`ATW`** | Auto Tracking White Balance（即時自動追蹤）|
| `VAR` | Variable 色溫（手動微調）|
| **`P2400K`** | 2400K |
| **`P2800K`** | 2800K |
| **`P3000K`** | 3000K |
| **`P3200K`** | 3200K（鎢絲燈）|
| **`P3700K`** | 3700K |
| **`P4300K`** | 4300K |
| **`P5000K`** | 5000K |
| **`P5600K`** | 5600K（日光）|
| **`P6300K`** | 6300K |
| **`P7500K`** | 7500K |
| **`P10000K`** | 10000K |
| `Tungsten` | = P3200K |
| `Daylight` | = P5600K |
| `Cloudy` | = P6300K(?) |
| ❌ `Auto` | Not Supported（用 ATW）|

⚠️ **Case sensitive**：`AUTO` work、`Auto` 不行（在 `$ShtSel`），但 `$WBalSel` `Auto` 不行、`ATW` 才是。
⚠️ **任意色溫值不支援**：`$ColTemp:=5600` 不行，只能在 11 個 K 預設值裡選

---

## 📷 Exposure

| Command | Query | Set | 範圍 | 用途 |
|---|---|---|---|---|
| **`$Irs`** | `$Irs:?` `$Irs:c` | `$Irs:=N` | 2970 ~ 8174 (internal) | **Iris 光圈** |
| `$AIrsSw` | `$AIrsSw:?` | `$AIrsSw:=On/=Off` | - | Auto Iris 開關 |
| `$AIrsLv` | `$AIrsLv:?` | `$AIrsLv:=N` | -50 ~ 50 | Auto Iris Level |
| **`$MGain`** | (無 query) | `$MGain:+1/-1/+5/-5` | step only | **Master Gain (ISO)** ⚠️ 只能 step，無法絕對值 |
| `$KneeSel` | `$KneeSel:?` | `$KneeSel:=Auto/Manual/Off` | - | Knee 設定 |

---

## ⚡ Shutter（2026-05-05 完整解出）

| Command | Query | Set | 用途 |
|---|---|---|---|
| **`$ShtSel`** | `$ShtSel:?` | `$ShtSel:=<mode>` | Shutter mode selector |
| **`$ShtFix`** | (無 query) | `$ShtFix:+1/-1/+3/-3` | **通用 shutter step**（任何 mode 下都 work）|
| **`$ShtSw`** | (無 query 看到) | `$ShtSw:=Off` | Shutter on/off |

### `$ShtSel` 完整模式清單（探測 6 個 work，case sensitive）

| Mode | 用途 |
|---|---|
| `FIX` | Fixed shutter（固定數值） |
| `OFF` | 關掉 shutter mode |
| `VAR` | Variable scan（synchro scan） |
| `SLOW` | Slow shutter（低光長曝光） |
| `SHQ` | Super High Quality (?) — 待確認 |
| `SyncScan` | Synchronized scan（拍 LCD 螢幕避免 banding） |
| `AUTO` | 自動（`Auto` 不行，必須大寫 `AUTO`） |
| ❌ `Auto` | Not Supported（case sensitive！） |

⚠️ Shutter 是 **step 控制**（相對調整），不是絕對值設定（無法直接設「1/60」）。
⚠️ `$ShtFix:±N` 在 FIX / SLOW 模式下都 work（命令名是 misnomer，實際是通用 step）
4 機同步要先確認所有相機 baseline shutter，再 step 校準。

---

## 🎯 Focus / Zoom

| Command | Query | Set | 範圍 | 用途 |
|---|---|---|---|---|
| `$AFcSw` | `$AFcSw:?` | `$AFcSw:=On/=Off` | - | Auto Focus 開關 |
| `$FcSpd` | `$FcSpd:c` | `$FcSpd:=N` | -6 ~ 6 | Focus Speed (連續) |
| `$ZmSpd` | `$ZmSpd:c` | `$ZmSpd:=N` | -8 ~ 8 | Zoom Speed (連續) |
| `$IAZoomSw` | `$IAZoomSw:?` | `$IAZoomSw:=On/=Off` | - | iA Zoom 智慧變焦 |

---

## 🎬 Recording

| Command | Set | 用途 |
|---|---|---|
| **`$MedOpeRecSs`** | `$MedOpeRecSs:t` | **Recording Start/Stop（trigger）** |
| `$MedOpeRecLp` | `$MedOpeRecLp:t` | Recording Loop？ |
| `$MedOpeRecChk` | `$MedOpeRecChk:t/#` | Recording Check |
| `$MedSt` | (server push) | 媒體狀態 (s10 / sA2 / sB0 等) |

---

## 🔧 Status / System

| Command | 用途 |
|---|---|
| `$Char` | OSD 螢幕資訊 (`:?` / `:sOff`) |
| `$BarSw` | Color Bars 開關 |
| `$Alarm` | 警告狀態（每秒推送） |
| `$KpAlive` | Keep Alive 心跳 (`:sOk`) ⚠️ **session timeout 邊界 12-20 秒之間**（12s alive, 20s 死）。**每 10 秒送一次最安全** |
| `$Connect` | 連線狀態 (`:=On` / `:sOn`) |
| `$AutoClock` | 自動時鐘同步 (`:!` 觸發) |
| `$MyName` | 客戶端報自己名字 (`:sRC_SemiProApp_iOS`) |
| `$YourName` | 相機 echo client 名字 |
| `$Sharp` | Sharpness（用 `:i-100,100` 格式 — 詳細 set 待逆向） |

---

## ❌ HC-X2 P2Control **不支援**（要相機端手動）

| 功能 | 原因 |
|---|---|
| **ND Filter** | 物理開關（HC-X2 機身有 ND 切換鈕） |
| **Frame Rate / System Freq** | server 回 Not Supported |
| **Codec / Recording Format** | server 回 Not Supported |
| **Color Matrix / DRS / Gamma** | server 回 Not Supported |
| **Tally** | server 回 Not Supported |
| **Time Code** | server 回 Not Supported |
| **直接設 Shutter 絕對值（如 1/60）** | 只支援 step 不支援絕對值 |
| **直接設 Master Gain dB 值** | 只支援 step 不支援絕對值 |

---

## 📐 Iris Internal Value ↔ F-stop 對照（2026-05-05 實測量化）

HC-X2 server 自動量化到 **13 個離散 quantum 點**（對應 1/3 stop 標準刻度）。
Set 任意 internal value，server round 到最近 quantum。

| Internal | 推測 F-stop | 1/3 stops from open |
|---|---|---|
| **2970** | **F1.8** (open) | 0 |
| 3169 | F2.0 | -1/3 |
| 3531 | F2.2 | -2/3 |
| **4000** | **F2.5** | -1 |
| 4526 | F2.8 | -4/3 |
| 4970 | F3.2 | -5/3 |
| 5531 | F3.5 | -2 |
| **6000** | **F4.0** | -7/3 |
| 6526 | F4.5 | -8/3 |
| 6918 | F5.0 | -3 |
| **7500** | **F5.6** | -10/3 |
| 8000 | F6.3 | -11/3 |
| **8174** | **Closed** | -inf |

**實測量化驗證**（set vs response）：

| Set | Response | Diff |
|---|---|---|
| 3000 | 3169 | +169 |
| 3500 | 3531 | +31 |
| 4500 | 4526 | +26 |
| 5000 | 4970 | -30 |
| 7000 | 6918 | -82 |

每 1/3 stop 約 **400-500 internal units**（平均 ~450）。
1 full stop ≈ ~1000 units（之前 hypothesis 證實）。

⚠️ F-stop 標籤是推測（基於 13 個 quantum 點對應 1/3 stop 刻度 + 標準鏡頭 F-stop 序列）。實際拍攝對照 zoom 位置可能略有差異（廣角 F1.8 / 望遠 F4.0 是 max aperture）。

### ⭐ 2026-05-05 後續發現：iris quantum **跟 zoom 位置連動**

從 zoom 操作的 pcap response 觀察到 **4140, 4339** 等**不在廣角 quantum 表內**的值。
推論：HC-X2 lens 是 zoom-dependent aperture（廣角 F1.8 / 望遠 F4.0），server 動態反映目前 zoom 位置下的真實 F-stop 對應 internal value。

**對 4 機 AI 校色的策略**：
- ❌ 不要假設 iris value 是固定 quantum（zoom 變了就不一樣）
- ✅ 4 機 sync zoom 到一致位置，再用同樣 iris value
- ✅ 或讓 4 機都 Auto Iris (`$AIrsSw:=On`)，AI 只動 RGain/BGain/MPed
- ✅ Iris 微調用 `$ShtFix` 風格的 step 命令邏輯（雖然 iris 沒 step 命令，但 set 同 internal value 在不同 zoom 會自動 quantize）

## 📡 UDP 49153 Telemetry Channel ✅ spec 確認

> **Spec §7.1 原文翻譯**：
> 「External terminal shall send 3 bytes packet, **`0xff 0x01 0xff`**, to 49153/UDP periodically (recommended interval is **every 5 seconds**). P2 equipment delivers above information to the port which external terminal used. P2 equipment **stops delivery if 3 bytes packet does not receive for 15 seconds**. P2 equipment can deliver information up to **5 external terminals**; additional requests beyond 5 are ignored, no warning message returns.」

### 心跳協議

```
Client → Camera:UDP 49153    bytes: 0xff 0x01 0xff   (每 5 秒)
Camera → Client:<src_port>   binary status push       (Camera 自動推到剛才 client 送過來的 src port)
```

⚠️ 不送心跳 15s → 相機停推。
⚠️ 同時最多 5 個 client。

### 9 種 notification packet types ✅ spec §7.1.1

| Type byte | 名稱 | 用途 | 我們/Elian 解了？ |
|---|---|---|---|
| `0x00` | Event | RecordingBegin/End / PlaybackBegin/End / UpdateContent / UpdateCameraSetting | ❌ **重要！錄影 begin/end 通知比 polling 好太多** |
| `0x01` | TimeCode | TC 推送 | ❌ 兩邊都沒解 |
| `0x02` | P2 Card residual | P2 卡剩餘 | ❌ 兩邊都沒解 |
| `0x03` | Power state | 電源狀態 | ❌ 兩邊都沒解 |
| `0x04` | Audio info | 音訊資訊 | ❌ **直播必備** |
| `0x06` | Optical setting | iris/focus/zoom/gamma/ND/CC/AWB/色溫/快門/master gain/lens model/frame rate | ✅ Elian 解出，我們已 port |
| `0x08` | Equipment status | 設備狀態 | ❌ 兩邊都沒解 |
| `0x09` | microP2 + total residual | microP2 卡 + 總剩餘 | ❌ 兩邊都沒解 |
| `0x0A` | (Camera Status — Elian 命名) | WB channel / R/B Gain / RGB Pedestal / iris control value | ✅ Elian 解出，我們已 port |
| `0x0B` | Status/Info change event | 狀態變更通知 | ❌ 兩邊都沒解 |

⚠️ 注意 spec 列 9 種（含 0x0A 不在裡面，但 Elian 觀察到實際有送 — 可能是 spec 後新增）

### `dgatwood/VISCAPTZ` 解出的 65-byte Optical (0x06) struct ⭐

完整 byte map（C struct 形式，每個 byte 都有名字）：
```c
struct p2_optical_data_t {
    uint8_t type;                    // 0x06
    uint8_t reserved[7];
    uint16_t focus_ft_high_low;      // bytes 8-9: focus 英呎
    uint16_t iris_high_low;          // bytes 10-11: iris value
    /* focus signed 12-bit float */  // bytes 12-13: focus 公尺 (12-bit float)
    /* zoom signed 12-bit float */   // bytes 14-15: zoom mm (12-bit float)
    char lens_model_name[30];        // bytes 14-43: lens model name
    uint16_t master_gain;             // bytes 44-45
    uint16_t shutter_speed;           // bytes 46-47
    uint8_t shutter_mode_dec;         // byte 48-49
    uint8_t gamma_mode;               // byte 50
    /* color_temp + atw_wb bitfield */ // bytes 52-53
    uint8_t nd_filter;                // byte 54
    uint8_t cc_filter;                // byte 55
    uint8_t flags1;                   // byte 57: ND_disp/iZoom/iris_type/rb_gain/iA/gain_mode/agc
    uint16_t vfr_frame_rate;          // bytes 58-59
    /* iA_zoom 12-bit float */         // bytes 60-61
    uint8_t flags2;                   // byte 62: awb_channel/color_temp_mag/awb_color_temp/iso_select
    uint16_t color_temp_GMg;          // bytes 63-64
};  // sizeof == 65
```

詳見官方 `Commands_of_CamCtl` §7.1.1 + [`dgatwood/VISCAPTZ`](https://github.com/dgatwood/VISCAPTZ) `p2protocol.c`

## 🎥 UDP Live Preview Stream（H.264 Baseline）

HC-ROP App 用的低延遲 monitor stream — 跟 RTSP 不同 endpoint。

| 項目 | 值 |
|---|---|
| Transport | UDP, src port 50769 → dst 5100 |
| Frame size | ~30,400 bytes (IP fragmented) |
| Frame rate | ~30 fps |
| Codec | **H.264 Baseline Profile, Level 3.2** |
| Bitrate | ~7 Mbps |
| 解碼識別 | NAL unit start byte `0x67 0x42 0x32` (SPS, baseline, level 3.2) |

對 4 機 AI 校色用途：**比 RTSP 低延遲**（baseline profile, no B-frame），如果要做即時校色監看 UI 可以用這個取代 RTSP。但用 UDP，丟包會壞畫面。

---

## 🆕 spec 補充 — 我們還缺的高優先級命令

我們 client 目前只 wrap 26 個命令；spec 共 260 個。下面是 EFP / 4 機 broadcast 場景**真的會用到**的缺漏：

### Tier S — 必修（含 Bitfocus issue 點名的 bug）

| Command | 用途 | 為什麼急 |
|---|---|---|
| **`$GGain:=N`** | Green Gain | bitfocus#17 點名缺，HC ROP 有 |
| `$NdFil:?` （**只 Query，不能 set**）| ND Filter 當前位置（response: 0-14 valid / 15 NG / 0x80 not supported）| HC-X2 是**機械 ND 輪**（OFF / 1/4 / 1/16 / 1/64，機身實體桿）— set 不可能 work；只能 query 讓 UI 顯示當前位置 |
| **`$GamMode:=*`** | Gamma curve（V-25570L1 / V-504580L1 / VIDEO / HLG / V-Log / V-709 等）| 4 機色調統一靠這個 |

### Tier A — 高價值，加起來不難

| Command | 用途 |
|---|---|
| `$Abb:?` | Auto Black Balance trigger（配 `$Awb:?`）|
| `$Call:=On/Off` `$Call:?` | Call 指示燈（配 Tally 用於直播）|
| `$Alarm:?` `$Alarm:sOnN` | Alarm 通知，N = 閃爍頻率 |
| `$ShtSync:+*/-*` | Sync Scan step（拍 LCD 螢幕去 banding）|
| `$Vfr:=On/Off/OnOff` + `$FrameRate:+*/-*` | Variable Frame Rate（slow-mo）|
| `$UserMainSw:=On` + `$UserSw1..9:=On` | 9 個 USER 鍵虛擬按鍵（HC-X2 機身有實體鍵）|
| `$CamSftVer:?` | 韌體版本 |

### Tier B — 直播音控

| Command | 用途 |
|---|---|
| `$ACh1Vol:=N` ... `$ACh4Vol:=N` | 音訊 4 channel volume |
| `$ACh1Lv:=N` ... | 音訊 level |
| `$ACh1Limit:=On/Off` ... | 音訊 limiter |
| `$AMonVol:=N` `$AMonCh:=*` `$AMonDelay:=N` | 監聽輸出音量/聲道/延遲 |

### Tier C — 播放控制

| Command | 用途 |
|---|---|
| `$MedOpePlay:t` `$MedOpeStop:t` | 播放/停止 |
| `$MedOpeFf:t` `$MedOpeRew:t` | 快進/倒帶 |
| `$MedOpeRecLp:t` | Loop 錄影 |
| `$Thmb:?` | Thumbnail/clip browse |

### Tier D — 進階 menu nav 補完

| Command | 用途 |
|---|---|
| `$MenuTop:t` `$MenuBtm:t` | 跳到頂/底 |
| `$MenuCw:t` `$MenuCcw:t` | jog dial 順/逆時針 |
| `$MenuMsel:t` `$MenuCancel:t` | menu select / cancel |

### Tier E — 進階校色（少見但 spec 有）

完整 `$ColCorre*` (36 phase/sat per channel) + `$Cdl*` (ASC CDL 11 個) + `$LNMtrx*` (linear matrix 6 軸) + `$BlkGam` 系列 + `$RGam/$GGam/$BGam/$MGam` 個別 channel gamma + `$SkinDtl*` skin detail（瘦臉用）。

完整 260 命令清單見官方 `Commands_of_CamCtl`（上面公開 ZIP 內）。

---

## 🚨 Bitfocus issue tracker 點名的 HC-X2 bug

| Issue | 症狀 | 推測原因 |
|---|---|---|
| companion-module-panasonic-p2#27 | **R/B Gain `$RGain:=N` 在 HC-X2 上失敗**（HC ROP 可以）| 可能要先 `$WBalSel:=Preset` 切到非 ATW 模式，或要用 step `$RGain:+1` |
| companion-module-panasonic-p2#26 | Shutter speed setter 沒實作 | spec 有 `$ShtSync` `$ShtFix` `$ShtSlow` `$ShtSec` 等 |
| companion-module-panasonic-p2#17 | Green Gain 沒實作 | spec 有 `$GGain` |
| elianterelle/p2-camera-connection#3 | HC-X2000 連線後跳「Remote setting is disable」| 可能 device-info 響應差異（X2000 有 `<Remote>OFF</Remote>` 之類）|

---

## 🎯 NexAdn 留言 (companion-module-panasonic-p2#15) — 舊機 quirk

> 「**舊機（PX270 等）：每送完一個 CamCtl，camera 會主動斷 TCP**，client 必須重連」
> 「**新機（CX350 / EVA1 / 推測 HC-X2）**：TCP 保持常開，30s keepalive ok」
>
> MyName 通用值：`RC_AllianceApp`（最不挑機種）

---

## 🛠️ 5 大通訊類別 ✅ spec §6.1

`<P2Control>` 內**只能放一種**類別，不能混：

| 類別 | 用途 | 範例 |
|---|---|---|
| `<Query>` | 查詢 device info / shot list | `<Query Type="env"/>` |
| `<Add>` | 加入 entity（rare）| - |
| `<DeckCtl>` | Deck 控制（playback / ff / rew / play / stop / clip jump）| 我們沒用，spec §6.18-6.51 共 33 命令 |
| `<DeckConfig>` | Deck 配置（menu / scene file / user file / **CDL / 3D LUT 上傳**）| 我們沒用，spec §6.52-6.70 |
| `<CamCtl>` | 相機控制（我們唯一在用的）| 260 個 `$cmd` |

XML 限制：每個 `<P2Control>` envelope ≤ 16 KB，**例外**：DeckConfig 3D LUT File ≤ 500 KB。

## XML Top-Level Tags（不是 CamCtl 範圍）

### Authentication
| Tag | 用途 |
|---|---|
| `<Login>` | 送 username 開始登入 |
| `<Realm>` | Server 回 challenge realm（固定 `MovieRemote`） |
| `<Nonce>` | Server 回 challenge nonce（隨機 16 字） |
| `<Auth>` | Client 算 MD5 hash 回應 |
| `<SessionID>` | Server 指派 session 編號 |
| `<Response>` | Wraps Realm + Nonce |

### Init Round 1 (Query env)
| Tag | 用途 |
|---|---|
| `<Query Type="env"/>` | Client 主動查 device info |
| `<Version>` | 韌體版本 (2.0) |
| `<RTInfo>` `<Port>` | UDP telemetry port (49153/udp) |
| `<Device>` | Manufacturer / ModelName / SerialNo. / AdditionalFunction / CmdTimeout |
| `<Function>` | Ctrl_iAZoom / Thumb_RecModChg / Cmd_Focus / LiveView |

---

## EFP 多機 AI 校色實用清單

對 4 機架構，**Python client 已 work，可立刻用**：

```python
# 校色（最重要，AI vision 直接寫入）
cam.set_red_gain(N)           # -200 ~ 200
cam.set_blue_gain(N)          # -200 ~ 200
cam.set_master_pedestal(N)    # -200 ~ 200
cam.cam_ctl(f"$WBalSel:={p}") # 切 WB preset

# 曝光
cam.set_iris(N)               # 2970 ~ 8174
cam.cam_ctl("$AIrsSw:=Off")   # 關自動光圈
cam.cam_ctl("$MGain:+1")      # gain 步進（無絕對值）
cam.cam_ctl("$ShtFix:+1")     # shutter 步進

# 對焦/變焦
cam.cam_ctl("$AFcSw:=Off")    # 關自動對焦
cam.cam_ctl(f"$FcSpd:={n}")   # focus speed
cam.cam_ctl(f"$ZmSpd:={n}")   # zoom speed

# 錄影
cam.cam_ctl("$MedOpeRecSs:t") # 錄影 start/stop trigger

# 必須持續送（不然 session timeout）
cam.keep_alive()              # 每 < 5 秒送一次
```

---

## 📚 來源 / Prior Art（按重要性排）

1. **官方 spec ZIP**（無需登入）：
   `https://eww.pass.panasonic.co.jp/pro-av/support/content/guide/DEF/P2Protocol_and_Command.zip`
   → 138 頁 spec + 260 命令型錄 + 機型支援矩陣（公開下載，本 repo 不轉載）

2. **`elianterelle/p2-camera-connection`** (TypeScript, npm)
   `https://github.com/elianterelle/p2-camera-connection`
   → Bitfocus Companion 在用，HC-X2/X20/CX350/EVA1 實測 work

3. **`dgatwood/VISCAPTZ`** — `p2protocol.c` (1060 行 C, 65-byte UDP struct 完整 annotated)
   `https://github.com/dgatwood/VISCAPTZ`

4. **`bitfocus/companion-module-panasonic-p2`** (Companion 整合)
   `https://github.com/bitfocus/companion-module-panasonic-p2`
   - issue #27 R/B Gain HC-X2 bug
   - issue #26 Shutter speed 缺
   - issue #17 Green Gain 缺
   - issue #15 NexAdn PX270 transcript
   - issue #18 + multi-camera branch（多機 UDP port collision fix）

5. **HC-X2 操作手冊（NETWORK 章節）**
   `https://eww.pavc.panasonic.co.jp/hdw/oi/HC-X2/html/HC-X2-X20_DVQP2769_ger/0038.html`
   → 確認 `[HC ROP PORT]` 預設 49152，密碼 8-15 字

6. **HC ROP App 技術細節**：beerphilipp/taptrap (USENIX 2025) — 確認 Android APK 是 Qt-based（`org.qtproject.qt.android.bindings.QtActivity`），協議邏輯在 .so，標準 jadx 無效

7. **Cyanview integration** (CX350 商業實作參考)：
   `https://support.cyanview.com/docs/Integrations/Panasonic/CX350`
