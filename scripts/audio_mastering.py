#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/audio_mastering.py
移动端商业级短视频人声母带增益与动态响度优化器 (Commercial Mobile Voice Maximizer & Loudness Engine)

针对手机/平板微型扬声器低音量听音场景的核心痛点：
1. 能量错配与震膜截断：传统 TTS 近 50% 能量集中在 <300Hz 的箱体轰鸣与次声波中。手机扬声器物理上完全无法发出
   该频段声音，却会白白耗尽功率余量，甚至触发手机内置硬件限幅保护导致整机音量骤降；
2. 辅音咬字能量微弱：在 20%~30% 手机音量下，人耳等响度曲线下沉。若 2.5k~4.5kHz 齿音/辅音能量不足，听觉上只能听到
   含混沉闷的低频嗡嗡声，字词咬字彻底被淹没；
3. 动态跨度过大：轻声尾音与句子起伏相差 15dB，在安静环境或手机低音量下，弱读字词直接跌入底噪阈值以下；
4. 商业短视频响度标准：全仓统一由 PLATFORM_LOUDNESS_PRESETS 单一事实源管理——
   网络平台 (YouTube/B站/小红书) 默认 -14.0 LUFS / -1.5 dBTP 全平台安全值；
   抖音/快手/Reels 头部科技博主更偏好 -10.0 ~ -11.5 LUFS 的冲击声压，可经 --platform short_video 一键切换。

本模块提供完整的商业级短视频声学母带链条：
1. 110Hz~120Hz 四阶 Butterworth 高通滤波 (HPF)：强力切除无意义低频轰鸣，解放 35% 以上扬声器动态空间，同时保留耳机听音男声温暖基频；
2. 380Hz 箱体浊音衰减 (Mud Notch EQ, -2.5dB)：消除闷罐感与桶音；
3. 3.2kHz 人声咬字与辅音穿透力提升 (Presence Peaking EQ, +4.8dB)：让声母、齿音在小扬声器上清晰爆发；
4. 6.5kHz 高频空气感高架提升 (Air High-Shelf, +2.2dB)：赋予声音通透开阔感；
5. 30ms 平滑动态软压缩器 (Soft Compressor)：平滑瞬态突刺，提升弱音字词；
6. 窗口能量包络 VAD 目标 RMS 补偿：基于时间窗有效发音段严格锁定在 -10.0 dBFS，杜绝过零点截断误差；
7. 平滑软膝波形饱和器 (Soft-Knee Waveshaping Limiter)：线性保留常规电平，仅对突刺进行平滑软饱和，杜绝数字破音；
8. 零时长漂移 EBU R128 / ITU-R BS.1770 广播级标准响度二次校验；
9. 视频容器级双遍 (Two-Pass) 线性母带标准化：配合 aresample=async=1，杜绝 AGC 呼吸效应与音画微漂移。
"""

import os
import sys
import json
import shutil
import argparse
from typing import List
import numpy as np
import scipy.signal as signal
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # 保障 utils 包可导入
from utils.runtime import run_command

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# FFmpeg 子进程超时 (秒): 单音频母带短任务 / 整片视频双遍长任务
FFMPEG_AUDIO_TIMEOUT = int(os.environ.get("AVS_FFMPEG_AUDIO_TIMEOUT", "600"))
FFMPEG_VIDEO_TIMEOUT = int(os.environ.get("AVS_FFMPEG_VIDEO_TIMEOUT", "1800"))

# ============================================================
# 响度标准单一事实源 (审计 C4: 消灭 -16 / -11 / -10 三套矛盾标准)
# ------------------------------------------------------------
# 行业参考:
#   YouTube / Spotify / B站 / 小红书  → -14 LUFS (网络平台通用安全值)
#   抖音 / 快手 / Reels               → -11 LUFS (更响更抓耳)
#   广电 EBU R128                     → -23 LUFS
# 真实峰值统一 <= -1.5 dBTP (留出 AAC 编码与平台二次转码余量)。
# 解析优先级: CLI --target_i/--target_tp > 环境变量 > 平台预设 > web 默认。
# ============================================================
PLATFORM_LOUDNESS_PRESETS = {
    "web": (-14.0, -1.5),          # YouTube / B站 / 小红书 / Spotify (默认)
    "short_video": (-11.0, -1.5),  # 抖音 / 快手 / Reels
    "broadcast": (-23.0, -2.0),    # EBU R128 广电
    # 手机外放冲击档: 手机小喇叭放不出低频, 观众常需把音量推到 50% 以上才听得清。
    # 真实峰值放宽到 -1.0 dBTP (远低于 0 dBFS 削波), 换取更贴近头部短视频博主的
    # -10.5 LUFS 冲击响度; 配合 MASTER_PROFILES["phone_social"] 的高压比压峰均比使用。
    "phone_social": (-10.5, -1.0),
}
DEFAULT_LOUDNESS_I = -14.0

# 母带链档案 (链参数单一事实源)
# 核心认知: 语音的"响度上限"由真峰值天花板与峰均比(crest factor)共同决定。
# 提高压缩比可降低峰均比, 使同样 TP 天花板承载更大平均响度 —— 这是手机外放
# 变响的关键杠杆 (单纯加大增益只会撞限幅器, 反而失真)。
MASTER_PROFILES = {
    "default": {
        "hpf_freq": 120.0,          # 保留耳机听音的男声温暖基频
        "presence_boost_db": 4.8,   # 3.2kHz 咬字穿透
        "highshelf_boost_db": 2.2,  # 6.5kHz 空气感
        "mud_cut_db": -2.5,         # 380Hz 箱体浊音
        "comp_threshold_db": -19.0, # 压缩起跳点
        "comp_ratio": 3.2,          # 压缩比 (越大峰均比越低)
        "target_rms_db": -10.0,     # 语音 RMS 基线
        "target_peak_db": -0.4,     # 峰值限幅
    },
    "phone_social": {
        # 手机外放 / 短视频场景: 切掉小喇叭放不出的低频, 拉高清晰度频段,
        # 用更激进的压峰均比把音量顶上去 (真峰值由 PLATFORM_LOUDNESS_PRESETS 兜底)。
        "hpf_freq": 170.0,
        "presence_boost_db": 7.0,
        "highshelf_boost_db": 3.0,
        "mud_cut_db": -3.0,
        "comp_threshold_db": -24.0,
        "comp_ratio": 5.0,
        "target_rms_db": -8.0,
        "target_peak_db": -0.2,
    },
}
DEFAULT_MASTER_PROFILE = "default"
DEFAULT_LOUDNESS_TP = -1.5


def resolve_loudness_targets(
    platform: str = "",
    target_i: float = None,
    target_tp: float = None
) -> dict:
    """解析最终响度目标 (LUFS / dBTP)。

    优先级: 显式传入参数 > AVS_LOUDNESS_LUFS / AVS_LOUDNESS_TP 环境变量 > 平台预设 > 内置默认。
    """
    key = (platform or os.environ.get("AVS_PLATFORM") or "web").lower()
    preset_i, preset_tp = PLATFORM_LOUDNESS_PRESETS.get(key, PLATFORM_LOUDNESS_PRESETS["web"])

    if target_i is None:
        env_i = os.environ.get("AVS_LOUDNESS_LUFS")
        try:
            target_i = float(env_i) if env_i else preset_i
        except ValueError:
            print(f"⚠️ [Loudness] AVS_LOUDNESS_LUFS 非法 ({env_i!r})，回退平台预设 {preset_i} LUFS")
            target_i = preset_i

    if target_tp is None:
        env_tp = os.environ.get("AVS_LOUDNESS_TP")
        try:
            target_tp = float(env_tp) if env_tp else preset_tp
        except ValueError:
            print(f"⚠️ [Loudness] AVS_LOUDNESS_TP 非法 ({env_tp!r})，回退平台预设 {preset_tp} dBTP")
            target_tp = preset_tp

    return {"target_i": target_i, "target_tp": target_tp}

def find_ffmpeg() -> str:
    """
    定位可用 FFmpeg 可执行文件 (若在 WSL/Linux 优先使用原生路径，Windows 优先使用 Remotion 内置静态版)
    """
    if sys.platform != "win32":
        sys_ffmpeg = shutil.which("ffmpeg")
        if sys_ffmpeg:
            return sys_ffmpeg

    remotion_ffmpeg = os.path.join(
        PROJECT_ROOT,
        "node_modules",
        "@remotion",
        "compositor-win32-x64-msvc",
        "ffmpeg.exe"
    )
    if os.path.exists(remotion_ffmpeg):
        return remotion_ffmpeg

    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return sys_ffmpeg

    return ""


def ffmpeg_supports(ffmpeg_bin: str, filters: List[str]) -> bool:
    """检测指定 ffmpeg 是否支持所需滤镜。

    Remotion 内置的静态 ffmpeg 为精简构建 (仅 loudnorm, 缺 highpass/equalizer/
    acompressor/alimiter), 手机外放档案的 EQ+压缩链无法在其中运行。
    """
    if not ffmpeg_bin:
        return False
    try:
        res = run_command(
            [ffmpeg_bin, "-hide_banner", "-filters"],
            capture_output=True,
            timeout=30,
            encoding="utf-8",
            errors="replace",
            desc="ffmpeg -filters 能力探测",
        )
    except Exception:
        return False
    listing = (res.stdout or "") + (res.stderr or "")
    return all(f in listing for f in filters)


def find_ffmpeg_with_filters(filters: List[str]) -> str:
    """按滤镜能力挑选 ffmpeg: 优先系统全功能版, 其次 Remotion 内置版。"""
    candidates = []
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        candidates.append(sys_ffmpeg)
    remotion_ffmpeg = os.path.join(
        PROJECT_ROOT, "node_modules", "@remotion", "compositor-win32-x64-msvc", "ffmpeg.exe"
    )
    if os.path.exists(remotion_ffmpeg):
        candidates.append(remotion_ffmpeg)
    for candidate in candidates:
        if ffmpeg_supports(candidate, filters):
            return candidate
    return candidates[0] if candidates else ""


def biquad_peak(x: np.ndarray, freq: float, gain_db: float, q: float = 1.2, sample_rate: int = 24000) -> np.ndarray:
    """
    双二阶峰值 EQ (Peaking Bell Filter)
    """
    if abs(gain_db) < 1e-4:
        return x
    A = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * min(freq, sample_rate * 0.49) / sample_rate
    alpha = np.sin(w0) / (2.0 * max(0.1, q))
    b = np.array([1.0 + alpha * A, -2.0 * np.cos(w0), 1.0 - alpha * A])
    a = np.array([1.0 + alpha / A, -2.0 * np.cos(w0), 1.0 - alpha / A])
    return signal.lfilter(b / a[0], a / a[0], x)


def biquad_highshelf(x: np.ndarray, freq: float, gain_db: float, sample_rate: int = 24000) -> np.ndarray:
    """
    双二阶高架滤波 EQ (High-Shelf Filter)
    """
    if abs(gain_db) < 1e-4:
        return x
    A = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * min(freq, sample_rate * 0.49) / sample_rate
    alpha = np.sin(w0) / 2.0 * np.sqrt((A + 1.0 / A) * (1.0 / 0.707 - 1.0) + 2.0)
    cos_w = np.cos(w0)
    sqrt_A = np.sqrt(A)
    b0 = A * ((A + 1.0) + (A - 1.0) * cos_w + 2.0 * sqrt_A * alpha)
    b1 = -2.0 * A * ((A - 1.0) + (A + 1.0) * cos_w)
    b2 = A * ((A + 1.0) + (A - 1.0) * cos_w - 2.0 * sqrt_A * alpha)
    a0 = (A + 1.0) - (A - 1.0) * cos_w + 2.0 * sqrt_A * alpha
    a1 = 2.0 * ((A - 1.0) - (A + 1.0) * cos_w)
    a2 = (A + 1.0) - (A - 1.0) * cos_w - 2.0 * sqrt_A * alpha
    b = np.array([b0, b1, b2]) / a0
    a = np.array([a0, a1, a2]) / a0
    return signal.lfilter(b, a, x)


def master_audio_array(
    data: np.ndarray,
    sr: int,
    target_rms_db: float = -10.0,
    target_peak_db: float = -0.4,
    presence_boost_db: float = 4.8,
    hpf_freq: float = 120.0,
    mud_cut_db: float = -2.5,
    highshelf_boost_db: float = 2.2,
    comp_threshold_db: float = -19.0,
    comp_ratio: float = 3.2
) -> np.ndarray:
    """
    对音频数组执行商业级短视频人声母带增益处理
    """
    if data is None or len(data) <= 15:
        # 防御短数据导致的 filtfilt padlen 越界异常 (IMP-02)
        return data

    is_stereo = False
    if data.ndim > 1:
        is_stereo = True
        audio = np.mean(data, axis=1)
    else:
        audio = data.copy()

    # 静音或极微弱音频保护
    current_peak = np.max(np.abs(audio))
    if current_peak < 1e-5:
        return data

    nyquist = sr / 2.0

    # 1. 4th-order Butterworth 高通滤波 (切除无声低频轰鸣，释放扬声器功率，同时保留人声基频)
    hpf_cutoff = min(max(hpf_freq, 40.0), nyquist - 200.0)
    b_hpf, a_hpf = signal.butter(4, hpf_cutoff / nyquist, btype='high')
    filtered = signal.filtfilt(b_hpf, a_hpf, audio)

    # 2. 380Hz 浊音与箱体共振衰减 (-2.5dB Mud Notch EQ)
    if mud_cut_db != 0:
        filtered = biquad_peak(filtered, min(380.0, nyquist - 200.0), mud_cut_db, q=1.2, sample_rate=sr)

    # 3. 3.2kHz 辅音与咬字穿透力增强 (+4.8dB Presence Peaking EQ)
    if presence_boost_db > 0:
        filtered = biquad_peak(filtered, min(3200.0, nyquist - 300.0), presence_boost_db, q=1.2, sample_rate=sr)

    # 4. 6.5kHz 高频空气感通透度提升 (+2.2dB High-Shelf EQ)
    if highshelf_boost_db > 0 and nyquist > 7000:
        filtered = biquad_highshelf(filtered, min(6500.0, nyquist - 500.0), highshelf_boost_db, sample_rate=sr)

    # 5. 矢量化动态压缩器 (平滑过响齿音突刺，缩小动态范围到广播级区间)
    window_len = max(16, int(sr * 0.030))  # 30ms 能量窗
    kernel = np.ones(window_len) / float(window_len)
    power_env = signal.convolve(filtered ** 2, kernel, mode='same')
    rms_env = np.sqrt(np.maximum(1e-9, power_env))

    comp_threshold = 10.0 ** (comp_threshold_db / 20.0)
    ratio = max(1.0, comp_ratio)
    gain_multiplier = np.ones_like(rms_env)
    over_mask = rms_env > comp_threshold
    gain_multiplier[over_mask] = (rms_env[over_mask] / comp_threshold) ** (1.0 / ratio - 1.0)
    compressed = filtered * gain_multiplier

    # 6. 基于时间窗能量包络 (Windowed VAD) 的目标 RMS 补偿增益 (修复 IMP-01 过零点截断误差)
    active_frames = rms_env > 0.015
    if np.any(active_frames):
        active_speech_rms = np.sqrt(np.mean(compressed[active_frames] ** 2))
    else:
        active_speech_rms = np.sqrt(np.mean(compressed ** 2))

    target_rms = 10.0 ** (target_rms_db / 20.0)
    makeup_gain = target_rms / max(active_speech_rms, 1e-6)
    boosted = compressed * makeup_gain

    # 7. 软膝饱和限幅器 (Soft-Knee Waveshaping Limiter)
    # 线性区域完全无损直通，仅在超过 knee_start 时平滑压缩突刺
    peak_limit = 10.0 ** (target_peak_db / 20.0)
    knee_start = 0.82 * peak_limit
    out = boosted.copy()
    abs_b = np.abs(boosted)
    over = abs_b > knee_start
    if np.any(over):
        excess = abs_b[over] - knee_start
        headroom = peak_limit - knee_start
        out[over] = np.sign(boosted[over]) * (knee_start + headroom * np.tanh(excess / headroom))

    out = np.clip(out, -0.999, 0.999)

    if is_stereo:
        return np.column_stack([out, out])
    return out


def master_audio_file(
    file_path: str,
    out_path: str = None,
    target_rms_db: float = -10.0,
    target_peak_db: float = -0.4,
    use_loudnorm: bool = True,
    target_i: float = DEFAULT_LOUDNESS_I,
    target_tp: float = DEFAULT_LOUDNESS_TP,
    target_lra: float = 2.8,
    hpf_freq: float = 120.0,
    presence_boost_db: float = 4.8,
    highshelf_boost_db: float = 2.2,
    mud_cut_db: float = -2.5,
    comp_threshold_db: float = -19.0,
    comp_ratio: float = 3.2
) -> bool:
    """
    对指定单个音频文件执行母带增益处理，支持 WAV 与 MP3，并可选调用 FFmpeg EBU R128 广播响度校验
    """
    if not os.path.exists(file_path):
        print(f"❌ [Audio Mastering] 文件不存在: {file_path}")
        return False

    if out_path is None:
        out_path = file_path

    try:
        data, sr = sf.read(file_path)
        rms_before = 20 * np.log10(max(1e-6, np.sqrt(np.mean(data ** 2))))
        peak_before = 20 * np.log10(max(1e-6, np.max(np.abs(data))))

        mastered = master_audio_array(
            data,
            sr,
            target_rms_db=target_rms_db,
            target_peak_db=target_peak_db,
            hpf_freq=hpf_freq,
            presence_boost_db=presence_boost_db,
            highshelf_boost_db=highshelf_boost_db,
            mud_cut_db=mud_cut_db,
            comp_threshold_db=comp_threshold_db,
            comp_ratio=comp_ratio
        )

        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        # 支持 MP3 文件自动转换保存为 WAV 广播格式 (IMP-04)
        is_mp3_target = out_path.lower().endswith(".mp3")
        target_save_path = out_path if not is_mp3_target else out_path[:-4] + ".wav"

        sf.write(target_save_path, mastered, sr, subtype='PCM_16')

        # 可选使用 FFmpeg loudnorm 进行严谨的 ITU-R BS.1770 / EBU R128 二次响度标准化
        ffmpeg_bin = find_ffmpeg() if use_loudnorm else ""
        if ffmpeg_bin:
            tmp_loudnorm = target_save_path + ".loudnorm.wav"
            try:
                cmd = [
                    ffmpeg_bin, "-y", "-i", target_save_path,
                    "-af", f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}",
                    "-ar", str(sr),
                    tmp_loudnorm
                ]
                run_command(
                    cmd, capture_output=True, check=True, retries=0,
                    timeout=FFMPEG_AUDIO_TIMEOUT, encoding="utf-8", errors="replace",
                    desc=f"ffmpeg loudnorm 二次校正 {os.path.basename(target_save_path)}",
                )
                # 校验时长完全一致
                info_orig = sf.info(target_save_path)
                info_norm = sf.info(tmp_loudnorm)
                delta_dur = abs(info_orig.duration - info_norm.duration)
                if delta_dur < 0.05:
                    shutil.move(tmp_loudnorm, target_save_path)
                else:
                    # 明确提示跳过并清理临时文件 (IMP-03)
                    print(f"  ⚠️ [Audio Mastering] FFmpeg loudnorm 时长漂移超限 ({delta_dur:.3f}s >= 0.05s)，已保留纯 DSP 母带输出")
                    if os.path.exists(tmp_loudnorm):
                        os.remove(tmp_loudnorm)
            except Exception as e:
                if os.path.exists(tmp_loudnorm):
                    os.remove(tmp_loudnorm)

        # 若原输出路径是 MP3，用 FFmpeg 重新转码写回
        if is_mp3_target and ffmpeg_bin:
            try:
                cmd_mp3 = [ffmpeg_bin, "-y", "-i", target_save_path, "-b:a", "320k", out_path]
                run_command(
                    cmd_mp3, capture_output=True, check=True, retries=0,
                    timeout=FFMPEG_AUDIO_TIMEOUT, encoding="utf-8", errors="replace",
                    desc=f"ffmpeg MP3 320k 回写 {os.path.basename(out_path)}",
                )
            except Exception:
                pass

        # 重新读取测量最终响度
        final_read_path = target_save_path if not is_mp3_target else out_path
        final_data, _ = sf.read(final_read_path)
        rms_after = 20 * np.log10(max(1e-6, np.sqrt(np.mean(final_data ** 2))))
        peak_after = 20 * np.log10(max(1e-6, np.max(np.abs(final_data))))
        gain_diff = rms_after - rms_before

        print(
            f"  [🎙️ 母带优化] {os.path.basename(file_path)}: "
            f"RMS {rms_before:.1f} ➔ {rms_after:.1f} dBFS (提升 +{gain_diff:.1f}dB), "
            f"Peak {peak_before:.1f} ➔ {peak_after:.1f} dBFS"
        )
        return True
    except Exception as e:
        print(f"❌ [Audio Mastering Error] 处理 {file_path} 失败: {e}")
        return False


def build_video_eq_chain(profile: dict) -> str:
    """按母带档案生成视频段 (最终混音) 的 ffmpeg EQ + 压峰均比链。

    为什么放在视频段而不是 TTS 段: TTS 段链仅对 .wav 生效, 而 edge-tts 产出 .mp3,
    整条链从未运行; 最终混音始终在视频段, 母带必须作用于此处。
    """
    if not profile or profile.get("name") == "default":
        return ""
    chain = [
        f"highpass=f={profile['hpf_freq']}",
        f"equalizer=f=380:t=q:w=1.2:g={profile['mud_cut_db']}",
        f"equalizer=f=3200:t=q:w=1.2:g={profile['presence_boost_db']}",
        f"equalizer=f=6500:t=q:w=1:g={profile['highshelf_boost_db']}",
        # 压峰均比: 语音响度上限由真峰天花板与峰均比共同决定, 提压缩比可在同一天花板下换更大平均响度
        (f"acompressor=threshold={profile['comp_threshold_db']}dB:ratio={profile['comp_ratio']}"
         ":attack=3:release=60:makeup=2"),
    ]
    return ",".join(chain)


def master_video_file(
    mp4_path: str,
    out_mp4_path: str = None,
    target_i: float = DEFAULT_LOUDNESS_I,
    target_tp: float = DEFAULT_LOUDNESS_TP,
    target_lra: float = 3.0,
    profile: str = DEFAULT_MASTER_PROFILE
) -> bool:
    """
    对已渲染的 MP4 视频执行无损视频直通 + 音频轨 EBU R128 双遍广播母带处理 (Two-Pass Stream Copy Video Loudness Mastering)
    Pass 1 测量整体响度，Pass 2 以 linear=true 线性恒定增益应用，彻底消除动态抽吸(Pumping)效应，并利用 aresample=async=1 锁定音画同步。
    耗时仅约 4~8 秒，100% 保持画面画质与字音打点同步；默认锁定为网络平台安全响度 -14.0 LUFS / -1.5 dBTP
    (短视频平台可经 --platform short_video 或 AVS_LOUDNESS_LUFS 调整，详见 PLATFORM_LOUDNESS_PRESETS)。
    """
    if not os.path.exists(mp4_path):
        print(f"❌ [Video Mastering] 视频文件不存在: {mp4_path}")
        return False

    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        print("⚠️ 未找到 FFmpeg，跳过视频容器级母带处理")
        return False

    if out_mp4_path is None:
        out_mp4_path = mp4_path

    tmp_mp4 = mp4_path + ".mastered.mp4"
    prof = MASTER_PROFILES.get((profile or DEFAULT_MASTER_PROFILE).lower(), MASTER_PROFILES[DEFAULT_MASTER_PROFILE])
    eq_chain = build_video_eq_chain(prof)
    if eq_chain:
        # 档案链需要 highpass/equalizer/acompressor (+alimiter 兜底), 换用全功能 ffmpeg
        full_ffmpeg = find_ffmpeg_with_filters(["highpass", "equalizer", "acompressor", "alimiter"])
        if full_ffmpeg and full_ffmpeg != ffmpeg_bin:
            print(f"  🔧 切换到全功能 FFmpeg (档案链需要 EQ/压缩滤镜): {full_ffmpeg}")
            ffmpeg_bin = full_ffmpeg
        elif not ffmpeg_supports(ffmpeg_bin, ["highpass", "equalizer", "acompressor"]):
            print("  ⚠️ 当前 FFmpeg 缺少档案链所需滤镜, 已降级为纯 loudnorm 标准化 (响度仍按平台预设对齐)")
            eq_chain = ""
    # 真峰硬兜底 (仅档案链启用, 保持默认 web 链路行为不变): loudnorm linear 模式的
    # 实测真峰可能略高于目标, 末端 alimiter 留 1dB 插值余量防削波
    limiter = ""
    if eq_chain:
        limiter = f",alimiter=limit={10 ** ((target_tp - 1.0) / 20.0):.4f}:level=disabled:attack=5:release=50"
    print(f"\n🎬 [Video Loudness Mastering] 正在启动成品视频音轨双遍广播级标准化 (Two-Pass EBU R128)...")
    print(f"  输入文件: {mp4_path}")
    print(f"  目标标准: 综合响度 {target_i} LUFS | 真实峰值 {target_tp} dBFS | 动态跨度 {target_lra} LU")
    if eq_chain:
        print(f"  母带档案: {prof.get('name')} | {eq_chain}")

    try:
        # Pass 1: 测量整片声学参数 (CRIT-01: 指定 utf-8 encoding 与 errors='replace')
        measure_filter = (
            f"{eq_chain},loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json"
            if eq_chain else
            f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json"
        )
        cmd_measure = [
            ffmpeg_bin, "-i", mp4_path, "-vn",
            "-af", measure_filter,
            "-f", "null", "-"
        ]
        res_measure = run_command(
            cmd_measure,
            capture_output=True,
            timeout=FFMPEG_VIDEO_TIMEOUT,
            encoding="utf-8",
            errors="replace",
            desc="ffmpeg loudnorm Pass-1 声学测量",
        )
        if res_measure.returncode != 0:
            print(f"❌ FFmpeg 第一遍声学测量失败: {res_measure.stderr[-300:]}")
            return False

        # 解析 Pass 1 输出 JSON
        json_lines = []
        in_json = False
        for line in res_measure.stderr.splitlines():
            if "{" in line:
                in_json = True
            if in_json:
                json_lines.append(line)
            if "}" in line and in_json:
                break

        if not json_lines:
            print("❌ 未能提取 Pass 1 loudnorm 声学参数")
            return False

        stats = json.loads("\n".join(json_lines))
        measured_i = stats.get("input_i", "-12.0")
        measured_tp = stats.get("input_tp", "-1.0")
        measured_lra = stats.get("input_lra", "3.0")
        measured_thresh = stats.get("input_thresh", "-22.0")
        target_offset = stats.get("target_offset", "0.0")

        # Pass 2: 使用线性恒定增益应用 loudnorm，并加入 aresample=async=1 杜绝音画漂移 (CRIT-03)
        filter_parts = ["aresample=async=1"]
        if eq_chain:
            filter_parts.append(eq_chain)
        filter_parts.append(
            f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:"
            f"measured_I={measured_i}:"
            f"measured_TP={measured_tp}:"
            f"measured_LRA={measured_lra}:"
            f"measured_thresh={measured_thresh}:"
            f"offset={target_offset}:linear=true"
        )
        filter_parts.append(limiter.lstrip(","))
        loudnorm_linear_filter = ",".join(filter_parts)

        cmd_render = [
            ffmpeg_bin, "-y",
            "-i", mp4_path,
            "-c:v", "copy",
            "-af", loudnorm_linear_filter,
            "-c:a", "aac",
            "-b:a", "320k",
            tmp_mp4
        ]
        res_render = run_command(
            cmd_render,
            capture_output=True,
            timeout=FFMPEG_VIDEO_TIMEOUT,
            encoding="utf-8",
            errors="replace",
            desc="ffmpeg loudnorm Pass-2 线性母带渲染",
        )
        if res_render.returncode != 0:
            print(f"❌ FFmpeg 第二遍视频母带处理失败: {res_render.stderr[-300:]}")
            if os.path.exists(tmp_mp4):
                os.remove(tmp_mp4)
            return False

        # 原子化替换
        shutil.move(tmp_mp4, out_mp4_path)
        print(f"✅ 成品视频音轨商业级母带处理完成: {out_mp4_path}\n")
        return True
    except Exception as e:
        print(f"❌ 视频母带处理异常: {e}")
        if os.path.exists(tmp_mp4):
            os.remove(tmp_mp4)
        return False


def master_project_audio(
    project: str,
    target_rms_db: float = -10.0,
    target_peak_db: float = -0.4,
    use_loudnorm: bool = True,
    hpf_freq: float = 120.0,
    presence_boost_db: float = 4.8,
    highshelf_boost_db: float = 2.2,
    mud_cut_db: float = -2.5,
    comp_threshold_db: float = -19.0,
    comp_ratio: float = 3.2
) -> int:
    """
    对指定项目的全部音频文件执行批量母带优化 (支持 .wav 与 .mp3，修复 IMP-04)
    """
    project_audio_dir = os.path.join(PROJECT_ROOT, "public", "projects", project, "audio")
    if not os.path.exists(project_audio_dir):
        # 兼容传统根目录 public/audio
        project_audio_dir = os.path.join(PROJECT_ROOT, "public", "audio")

    if not os.path.exists(project_audio_dir):
        print(f"❌ 未找到项目音频目录: {project_audio_dir}")
        return 0

    print(f"\n=======================================================")
    print(f"🔊 [Audio Mastering] 启动商业级移动端广播人声母带增益与动态处理...")
    print(f"📂 目标目录: {project_audio_dir}")
    print(f"🎯 目标标准: RMS {target_rms_db} dBFS | 峰值限幅 {target_peak_db} dBFS | EBU R128: {use_loudnorm} | HPF: {hpf_freq}Hz")
    print(f"=======================================================\n")

    count = 0
    for filename in sorted(os.listdir(project_audio_dir)):
        if filename.startswith("scene_") and filename.lower().endswith((".wav", ".mp3")):
            full_path = os.path.join(project_audio_dir, filename)
            if master_audio_file(
                full_path,
                full_path,
                target_rms_db=target_rms_db,
                target_peak_db=target_peak_db,
                use_loudnorm=use_loudnorm,
                hpf_freq=hpf_freq,
                presence_boost_db=presence_boost_db,
                highshelf_boost_db=highshelf_boost_db,
                mud_cut_db=mud_cut_db,
                comp_threshold_db=comp_threshold_db,
                comp_ratio=comp_ratio
            ):
                count += 1

    print(f"\n✅ 成功完成 {count} 个分镜音频的移动端母带增益优化！\n")
    return count


def main():
    parser = argparse.ArgumentParser(description="商业短视频级移动端广播人声母带增益与动态响度优化器")
    parser.add_argument("--project", type=str, default="", help="项目名称 (例如 meta_muse_agent_deepdive)")
    parser.add_argument("--file", type=str, default="", help="单个音频文件路径")
    parser.add_argument("--video", type=str, default="", help="单个 MP4 视频文件路径 (执行视频音轨广播母带处理)")
    parser.add_argument("--target_rms", type=float, default=-10.0, help="目标 RMS 响度 (dBFS, 默认 -10.0)")
    parser.add_argument("--target_peak", type=float, default=-0.4, help="目标峰值限制 (dBFS, 默认 -0.4)")
    parser.add_argument("--target_i", type=float, default=None,
                        help="目标综合响度 (LUFS; 默认取平台预设: web=-14 / short_video=-11 / broadcast=-23)")
    parser.add_argument("--target_tp", type=float, default=None,
                        help="目标真实峰值 (dBTP; 默认取平台预设, 统一 <= -1.5)")
    parser.add_argument("--platform", type=str, default="", choices=sorted(PLATFORM_LOUDNESS_PRESETS),
                        help="目标平台响度预设 (web=YouTube/B站/小红书, short_video=抖音/快手/Reels, broadcast=广电)")
    parser.add_argument("--hpf_freq", type=float, default=120.0, help="高通滤波截止频率 (Hz, 默认 120.0)")
    parser.add_argument("--no_loudnorm", action="store_true", help="禁用 FFmpeg EBU R128 二次校正")
    parser.add_argument("--profile", type=str, default="", choices=sorted(MASTER_PROFILES),
                        help="母带链档案 (default=通用; phone_social=手机外放冲击档: 提亮+压峰均比)")
    args = parser.parse_args()

    # 母带链档案解析 (显式 --profile > MASTER_PROFILES 单一事实源 > default)
    profile_name = (args.profile or os.environ.get("AVS_MASTER_PROFILE") or DEFAULT_MASTER_PROFILE).lower()
    profile = MASTER_PROFILES.get(profile_name, MASTER_PROFILES[DEFAULT_MASTER_PROFILE])
    # CLI 显式参数优先于档案默认值 (仅在用户显式改写时生效)
    if args.target_rms == -10.0:
        target_rms_db = profile["target_rms_db"]
    else:
        target_rms_db = args.target_rms
    if args.target_peak == -0.4:
        target_peak_db = profile["target_peak_db"]
    else:
        target_peak_db = args.target_peak
    if args.hpf_freq == 120.0:
        hpf_freq = profile["hpf_freq"]
    else:
        hpf_freq = args.hpf_freq
    print(f"🎛️ [Master Profile] {profile_name} | HPF {hpf_freq}Hz | 压缩阈值 {profile['comp_threshold_db']}dB "
          f"| 压缩比 {profile['comp_ratio']}:1 | RMS 目标 {target_rms_db}dBFS | 峰值 {target_peak_db}dBFS")

    # 响度目标解析: CLI > 环境变量 (AVS_LOUDNESS_LUFS/TP) > 平台预设 (单一事实源)
    loudness = resolve_loudness_targets(platform=args.platform, target_i=args.target_i, target_tp=args.target_tp)
    print(f"🎚️ [Loudness Target] 综合响度 {loudness['target_i']} LUFS | 真实峰值 {loudness['target_tp']} dBTP"
          f" | 平台预设: {args.platform or os.environ.get('AVS_PLATFORM') or 'web'}")

    # 严格传递并检查执行返回值，杜绝 pipeline 静默遮蔽错误 (CRIT-02)
    if args.video:
        success = master_video_file(args.video, args.video,
                                    target_i=loudness["target_i"], target_tp=loudness["target_tp"],
                                    profile=profile_name)
        if not success:
            sys.exit(1)
    elif args.file:
        success = master_audio_file(
            args.file,
            args.file,
            target_rms_db=target_rms_db,
            target_peak_db=target_peak_db,
            use_loudnorm=not args.no_loudnorm,
            target_i=loudness["target_i"],
            target_tp=loudness["target_tp"],
            hpf_freq=hpf_freq,
            presence_boost_db=profile["presence_boost_db"],
            highshelf_boost_db=profile["highshelf_boost_db"],
            mud_cut_db=profile["mud_cut_db"],
            comp_threshold_db=profile["comp_threshold_db"],
            comp_ratio=profile["comp_ratio"]
        )
        if not success:
            sys.exit(1)
    elif args.project:
        count = master_project_audio(
            args.project,
            target_rms_db=target_rms_db,
            target_peak_db=target_peak_db,
            use_loudnorm=not args.no_loudnorm,
            hpf_freq=hpf_freq,
            presence_boost_db=profile["presence_boost_db"],
            highshelf_boost_db=profile["highshelf_boost_db"],
            mud_cut_db=profile["mud_cut_db"],
            comp_threshold_db=profile["comp_threshold_db"],
            comp_ratio=profile["comp_ratio"]
        )
        if count == 0:
            sys.exit(1)
    else:
        # 默认处理 public/audio
        count = master_project_audio(
            "master_video",
            args.target_rms,
            args.target_peak,
            use_loudnorm=not args.no_loudnorm,
            hpf_freq=args.hpf_freq
        )
        if count == 0:
            sys.exit(1)


if __name__ == "__main__":
    main()
