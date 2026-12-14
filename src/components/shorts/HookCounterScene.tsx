import React from 'react';
import { interpolate, spring } from 'remotion';
import { useSafeFrameConfig } from './useSafeFrameConfig';
import { ThemeConfig } from '../../styles/theme';

/**
 * 黄金三秒钩子场景 (W7-8 补强)
 *
 * 短视频留存铁律: 前 3 秒必须"夸张吸睛"——观众要在一瞥之内明白冲突/悬念,
 * 否则划走。本组件把钩子三要素做成确定性视觉:
 *   1. 巨型视觉锤 (bigText): 一眼可读的超大字, 承担"夸张"职责;
 *   2. 冲突断言 (title): 一句话点破反差, 制造信息缺口 (open loop);
 *   3. 进度锚点 (progress): 系列内容的连续性凭证, 让观众产生追更预期。
 *
 * 视觉风格: 浅色纸感 (与 editorial-paper-light 主题同源), 高饱和强调色块,
 * 避免深色底导致的"信息压抑感" —— 信息类内容需要浅底高对比以提高可读性。
 */

export interface HookCounterProps {
  /** 巨型主视觉文字 (如 "4 个字" / "19 天") */
  bigText: string;
  /** 一句话冲突钩子 (制造信息缺口) */
  title: string;
  /** 顶部角标 (如 "3 秒钩子" / "DAY 20") */
  badge?: string;
  /** 进度锚点: 当前/总计 + 说明 */
  progress?: { current: number; total: number; label?: string };
  /** 主强调色 (色块/描边/高亮) */
  accent?: string;
  category?: string;
  /** 底部提示 (如 "看完这条你会知道……") */
  kicker?: string;
}

export const HookCounterScene: React.FC<HookCounterProps & { theme?: ThemeConfig }> = ({
  bigText,
  title,
  badge,
  progress,
  accent = '#e11d48',
  category,
  kicker,
  theme: _theme,
}) => {
  const { frame, fps } = useSafeFrameConfig();

  // 入场: 数字砸入 (overshoot) + 标题上浮
  const punch = spring({ frame, fps, config: { damping: 9, stiffness: 170, mass: 0.7 } });
  const rise = spring({ frame: frame - 6, fps, config: { damping: 18, stiffness: 120 } });
  const barWidth = progress
    ? interpolate(
        frame,
        [fps * 0.5, fps * 1.6],
        [0, Math.min(1, progress.current / Math.max(1, progress.total))],
        { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' },
      )
    : 0;

  return (
    <div
      style={{
        width: '100%',
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'center',
        alignItems: 'center',
        padding: '4% 7%',
        backgroundColor: '#faf7f0',
        backgroundImage: 'radial-gradient(circle at 12% 18%, rgba(225,29,72,0.10), transparent 46%), radial-gradient(circle at 88% 82%, rgba(37,99,235,0.10), transparent 46%)',
        fontFamily: '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif',
        position: 'relative',
        overflow: 'hidden',
      }}
    >
      {/* 斜切强调色块 (制造视觉张力) */}
      <div
        style={{
          position: 'absolute',
          left: '-4%',
          top: '12%',
          width: '34%',
          height: '76%',
          backgroundColor: accent,
          opacity: 0.1,
          transform: `rotate(-8deg) translateY(${interpolate(punch, [0, 1], [60, 0])}px)`,
          borderRadius: 24,
        }}
      />

      {badge ? (
        <div
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 10,
            padding: '8px 20px',
            borderRadius: 999,
            backgroundColor: accent,
            color: '#ffffff',
            fontSize: 22,
            fontWeight: 800,
            letterSpacing: '0.14em',
            marginBottom: 26,
            opacity: rise,
            transform: `translateY(${interpolate(rise, [0, 1], [24, 0])}px)`,
          }}
        >
          {badge}
        </div>
      ) : null}

      {/* 巨型视觉锤 */}
      <div
        style={{
          fontSize: 168,
          fontWeight: 900,
          lineHeight: 0.94,
          letterSpacing: '-0.045em',
          color: '#0f172a',
          textAlign: 'center',
          transform: `scale(${interpolate(punch, [0, 1], [0.72, 1.0])})`,
          opacity: Math.min(1, punch * 1.4),
        }}
      >
        {bigText}
      </div>

      {/* 冲突断言 (信息缺口) */}
      <div
        style={{
          marginTop: 30,
          maxWidth: '78%',
          fontSize: 46,
          fontWeight: 800,
          lineHeight: 1.32,
          textAlign: 'center',
          color: '#1e293b',
          opacity: rise,
          transform: `translateY(${interpolate(rise, [0, 1], [28, 0])}px)`,
        }}
      >
        {title}
      </div>

      {/* 进度锚点 (系列连续性) */}
      {progress ? (
        <div
          style={{
            marginTop: 46,
            width: '58%',
            opacity: rise,
          }}
        >
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              fontSize: 20,
              fontWeight: 700,
              color: '#64748b',
              marginBottom: 10,
            }}
          >
            <span>{progress.label || '进度'}</span>
            <span style={{ color: accent }}>
              {progress.current} / {progress.total}
            </span>
          </div>
          <div
            style={{
              height: 14,
              borderRadius: 999,
              backgroundColor: 'rgba(15,23,42,0.10)',
              overflow: 'hidden',
            }}
          >
            <div
              style={{
                width: `${barWidth * 100}%`,
                height: '100%',
                borderRadius: 999,
                backgroundColor: accent,
              }}
            />
          </div>
        </div>
      ) : null}

      {kicker ? (
        <div
          style={{
            marginTop: 34,
            fontSize: 24,
            fontWeight: 600,
            color: '#64748b',
            opacity: rise,
          }}
        >
          {kicker}
        </div>
      ) : null}

      {category ? (
        <div
          style={{
            position: 'absolute',
            left: 44,
            bottom: 38,
            fontSize: 20,
            fontWeight: 700,
            letterSpacing: '0.16em',
            color: '#94a3b8',
          }}
        >
          {category}
        </div>
      ) : null}
    </div>
  );
};
