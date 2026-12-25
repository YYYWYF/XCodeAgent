import type { ReactElement } from 'react'
import { cx } from '../../utils'
import './UiDesignMascotLoader.less'

type Props = {
  /** 当前后台生成阶段，用于微调卡通小画师的动作与画布状态。 */
  stage?: string
}

/** 卡通风格 UI 小画师 SVG 动效插画：纯内联矢量 + 主题变量，完整兼容明暗双主题与减弱动效偏好。 */
export default function UiDesignMascotLoader({ stage = 'generating' }: Props): ReactElement {
  const isValidating = stage === 'validating'
  const isRepairing = stage === 'repairing'
  const isQueued = stage === 'queued'

  return (
    <div
      aria-hidden="true"
      className={cx(
        'ui-design-mascot',
        isValidating && 'is-validating',
        isRepairing && 'is-repairing',
        isQueued && 'is-queued'
      )}
    >
      <svg
        className={cx('ui-design-mascot-svg')}
        fill="none"
        viewBox="0 0 184 126"
        xmlns="http://www.w3.org/2000/svg"
      >
        {/* 柔和地面投影，随小画师悬浮微微呼吸 */}
        <ellipse className={cx('ui-design-mascot-shadow')} cx="92" cy="115" rx="56" ry="7" />

        {/* 背景浮动小星星与气泡装饰 */}
        <g className={cx('ui-design-mascot-sparkles')}>
          <path
            className={cx('ui-design-mascot-star', 'is-s1')}
            d="M28 28 L30.6 33.4 L36 36 L30.6 38.6 L28 44 L25.4 38.6 L20 36 L25.4 33.4 Z"
          />
          <path
            className={cx('ui-design-mascot-star', 'is-s2')}
            d="M158 22 L159.9 26.1 L164 28 L159.9 29.9 L158 34 L156.1 29.9 L152 28 L156.1 26.1 Z"
          />
          <circle className={cx('ui-design-mascot-bubble', 'is-b1')} cx="150" cy="48" r="3.5" />
          <circle className={cx('ui-design-mascot-bubble', 'is-b2')} cx="36" cy="84" r="3" />
          <circle className={cx('ui-design-mascot-bubble', 'is-b3')} cx="162" cy="86" r="2.5" />
        </g>

        {/* 右侧悬浮迷你 UI 画板（展示正在“画出来”的页面线框与卡片） */}
        <g className={cx('ui-design-mascot-board')}>
          <rect className={cx('ui-design-mascot-board-bg')} height="68" rx="12" width="76" x="92" y="26" />
          {/* 迷你窗口顶栏三圆点 */}
          <circle className={cx('ui-design-mascot-dot', 'is-d1')} cx="103" cy="36" r="2.6" />
          <circle className={cx('ui-design-mascot-dot', 'is-d2')} cx="111" cy="36" r="2.6" />
          <circle className={cx('ui-design-mascot-dot', 'is-d3')} cx="119" cy="36" r="2.6" />
          <line className={cx('ui-design-mascot-board-divider')} x1="96" x2="164" y1="43" y2="43" />
          {/* 正在逐块绘制的页面骨架条 */}
          <rect className={cx('ui-design-mascot-wire', 'is-w1')} height="10" rx="4" width="38" x="100" y="50" />
          <rect className={cx('ui-design-mascot-wire', 'is-w2')} height="10" rx="4" width="16" x="142" y="50" />
          <rect className={cx('ui-design-mascot-wire', 'is-w3')} height="22" rx="6" width="26" x="100" y="65" />
          <rect className={cx('ui-design-mascot-wire', 'is-w4')} height="9" rx="4" width="28" x="130" y="65" />
          <rect className={cx('ui-design-mascot-wire', 'is-w5')} height="9" rx="4" width="20" x="130" y="78" />
        </g>

        {/* 左侧卡通小画师主体（悬浮弹跳 + 眨眼 + 挥动画笔） */}
        <g className={cx('ui-design-mascot-buddy')}>
          {/* 小画家贝雷帽 */}
          <path
            className={cx('ui-design-mascot-beret')}
            d="M42 42 C41 25, 75 20, 84 35 C86 39, 82 44, 76 44 L46 44 C43 44, 42 43, 42 42 Z"
          />
          <path className={cx('ui-design-mascot-beret-stem')} d="M62 24 C63 19, 67 17, 70 19" strokeLinecap="round" />

          {/* 圆滚滚身体 */}
          <path
            className={cx('ui-design-mascot-body')}
            d="M45 78 C45 68, 79 68, 79 78 L82 96 C82 103, 42 103, 42 96 Z"
          />
          {/* 胸前紫色小徽章 */}
          <circle className={cx('ui-design-mascot-badge')} cx="62" cy="87" r="5" />

          {/* 圆圆脑袋与耳朵 */}
          <circle className={cx('ui-design-mascot-ear')} cx="42" cy="54" r="6" />
          <circle className={cx('ui-design-mascot-ear')} cx="82" cy="54" r="6" />
          <rect className={cx('ui-design-mascot-head')} height="34" rx="16" width="44" x="40" y="40" />

          {/* 面部屏幕与眨眼表情 */}
          <rect className={cx('ui-design-mascot-face')} height="22" rx="10" width="34" x="45" y="46" />
          <g className={cx('ui-design-mascot-eyes')}>
            <ellipse className={cx('ui-design-mascot-eye')} cx="55" cy="56" rx="2.6" ry="3.2" />
            <ellipse className={cx('ui-design-mascot-eye')} cx="69" cy="56" rx="2.6" ry="3.2" />
            <circle className={cx('ui-design-mascot-eye-shine')} cx="56" cy="54.8" r="1" />
            <circle className={cx('ui-design-mascot-eye-shine')} cx="70" cy="54.8" r="1" />
          </g>
          {/* 害羞小腮红 + 开心微笑 */}
          <ellipse className={cx('ui-design-mascot-blush')} cx="49.5" cy="60.5" rx="2.8" ry="1.6" />
          <ellipse className={cx('ui-design-mascot-blush')} cx="74.5" cy="60.5" rx="2.8" ry="1.6" />
          <path
            className={cx('ui-design-mascot-smile')}
            d={isQueued ? 'M59 61.5 L65 61.5' : 'M58.5 60.5 Q62 64.2 65.5 60.5'}
            strokeLinecap="round"
          />

          {/* 右手与魔法画笔/修补笔 */}
          <g className={cx('ui-design-mascot-arm')}>
            <path className={cx('ui-design-mascot-hand')} d="M77 80 C84 78, 89 74, 92 69" strokeLinecap="round" />
            <circle className={cx('ui-design-mascot-paw')} cx="92" cy="69" r="4.2" />
            {/* 魔法画笔 */}
            <path className={cx('ui-design-mascot-brush-stick')} d="M88 73 L106 55" strokeLinecap="round" />
            <path
              className={cx('ui-design-mascot-brush-tip')}
              d="M105 56 C108 51, 113 50, 115 52 C114 55, 111 58, 106 57 Z"
            />
          </g>

          {/* 校验阶段额外展示一枚小放大镜光环 */}
          {isValidating ? (
            <g className={cx('ui-design-mascot-loupe')}>
              <circle cx="136" cy="66" r="11" />
              <line strokeLinecap="round" x1="144" x2="152" y1="74" y2="82" />
            </g>
          ) : null}
        </g>
      </svg>
    </div>
  )
}
