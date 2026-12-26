import { useLayoutEffect, useRef } from 'react'

/** 将步骤条底线对齐当前标题，切换步骤时由样式负责平滑移动。 */
export function usePlanningStepIndicator(currentStep: number | null) {
  const trackRef = useRef<HTMLOListElement>(null)

  // 在绘制前计算位置，避免切换时先闪回起点。
  useLayoutEffect(() => {
    const track = trackRef.current
    const title = track?.querySelector<HTMLElement>('[aria-current="step"] strong')
    if (!track || !title) return

    // 标题在窄屏会居中，按相对位置计算以兼容不同的定位容器。
    const align = (): void => {
      const rect = title.getBoundingClientRect()
      track.style.setProperty('--step-left', `${rect.left - track.getBoundingClientRect().left}px`)
      track.style.setProperty('--step-width', `${rect.width}px`)
    }
    align()
    const observer = new ResizeObserver(align)
    observer.observe(track)
    observer.observe(title)
    return () => observer.disconnect()
  }, [currentStep])

  return trackRef
}
