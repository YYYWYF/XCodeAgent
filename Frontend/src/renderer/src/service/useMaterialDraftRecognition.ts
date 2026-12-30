import { useEffect, useRef, useState } from 'react'
import type { RequirementFileDraft, RequirementImageDraft } from '../typings'
import { recognizeRequirementImage, recognizeRequirementImages } from './requirementMaterials'
import { recognizeRequirementFile } from './requirementMaterialFiles'
import type { MaterialLiveOutput } from './requirementMaterialLiveOutput'

type RecognitionOptions = {
  images: RequirementImageDraft[]
  files: RequirementFileDraft[]
  context?: string
  disabled?: boolean
  onImagesChange: (value: RequirementImageDraft[]) => void
  onFilesChange: (value: RequirementFileDraft[]) => void
  onMaterialsChanged?: () => void
}

/** 用最新列表替换单个草稿，避免异步识别回执覆盖用户刚做的其他修改。 */
function replaceDraft<T extends { id: string }>(list: T[], next: T): T[] {
  return list.map((item) => item.id === next.id ? next : item)
}

/** 新上传材料自动进入识别队列；同批图片联合识别，其他材料串行排队，失败项仅在用户点击重试后重新入队。 */
export function useMaterialDraftRecognition({
  images, files, context = '', disabled, onImagesChange, onFilesChange, onMaterialsChanged
}: RecognitionOptions): {
  progress: Record<string, string>
  liveOutputs: Record<string, MaterialLiveOutput>
  queuedIds: string[]
  start: (id?: string) => void
  stop: (id: string) => void
  updateFile: (next: RequirementFileDraft) => void
  removeImage: (id: string) => void
  removeFile: (id: string) => void
} {
  const imagesRef = useRef(images)
  const filesRef = useRef(files)
  const callbacks = useRef({ onImagesChange, onFilesChange, onMaterialsChanged })
  const active = useRef<{ ids: string[]; controller: AbortController }>()
  const [activeId, setActiveId] = useState<string>()
  const [progress, setProgress] = useState<Record<string, string>>({})
  const [liveOutputs, setLiveOutputs] = useState<Record<string, MaterialLiveOutput>>({})
  imagesRef.current = images
  filesRef.current = files
  callbacks.current = { onImagesChange, onFilesChange, onMaterialsChanged }

  /** 更新图片并通知外部监听器材料列表已变化。 */
  const updateImage = (next: RequirementImageDraft): void => {
    const value = replaceDraft(imagesRef.current, next)
    imagesRef.current = value
    callbacks.current.onImagesChange(value)
    callbacks.current.onMaterialsChanged?.()
  }

  /** 更新文档或原型文件，保留其他文件已经完成的识别结果。 */
  const updateFile = (next: RequirementFileDraft): void => {
    const value = replaceDraft(filesRef.current, next)
    filesRef.current = value
    callbacks.current.onFilesChange(value)
    callbacks.current.onMaterialsChanged?.()
  }

  /** 失败项手动重试入口：清除失败状态恢复为 pending，立即交由自动队列调度。 */
  const start = (id?: string): void => {
    if (disabled) return
    imagesRef.current.filter((item) => id ? item.id === id : item.status === 'failed').forEach((image) => {
      if (image.status === 'failed') updateImage({ ...image, status: 'pending', error: undefined })
    })
    filesRef.current.filter((item) => id ? item.id === id : item.status === 'failed').forEach((file) => {
      if (file.status === 'failed') updateFile({ ...file, status: 'pending', error: undefined })
    })
  }

  /** 同批图片共享一个进度与模型尾流，列表中的每一张都能看到真实状态。 */
  const reportProgress = (ids: string[], message: string, liveOutput?: MaterialLiveOutput): void => {
    setProgress((previous) => ({ ...previous, ...Object.fromEntries(ids.map((id) => [id, message])) }))
    if (liveOutput) {
      setLiveOutputs((previous) => ({ ...previous, ...Object.fromEntries(ids.map((id) => [id, liveOutput])) }))
    }
  }

  /** 停止当前项或其联合识别批次，同批成员明确失败并可分别重试，不会自动重跑。 */
  const stop = (id: string): void => {
    const ids = active.current?.ids.includes(id) ? active.current.ids : [id]
    if (active.current?.ids.includes(id)) {
      active.current.controller.abort()
    }
    imagesRef.current
      .filter((item) => ids.includes(item.id) && item.status === 'recognizing')
      .forEach((image) => {
        updateImage({ ...image, status: 'failed', error: '已停止识别，可单独重试。' })
      })
    filesRef.current
      .filter((item) => ids.includes(item.id) && item.status === 'recognizing')
      .forEach((file) => {
        updateFile({ ...file, status: 'failed', error: '已停止识别，可单独重试。' })
      })
  }

  /** 移除图片及其临时状态；若属于在途批次，其余成员转为可重试而不自动重新请求。 */
  const removeImage = (id: string): void => {
    if (active.current?.ids.includes(id)) {
      const remaining = active.current.ids.filter((item) => item !== id)
      active.current.controller.abort()
      imagesRef.current.filter((item) => remaining.includes(item.id)).forEach((image) => {
        updateImage({ ...image, status: 'failed', error: '同批图片已变化，请重新识别。' })
      })
    }
    const value = imagesRef.current.filter((item) => item.id !== id)
    imagesRef.current = value
    callbacks.current.onImagesChange(value)
    callbacks.current.onMaterialsChanged?.()
  }

  /** 移除文档或原型及其 ZIP 展开结果，不影响其他材料。 */
  const removeFile = (id: string): void => {
    if (active.current?.ids.includes(id)) active.current.controller.abort()
    const value = filesRef.current.filter((item) => item.id !== id)
    filesRef.current = value
    callbacks.current.onFilesChange(value)
    callbacks.current.onMaterialsChanged?.()
  }

  useEffect(() => {
    if (disabled || active.current) return
    const imageBatch = images.filter((item) => item.status === 'pending')
    const file = imageBatch.length ? undefined : files.find((item) => item.status === 'pending')
    if (!imageBatch.length && !file) return
    const ids = imageBatch.length ? imageBatch.map((item) => item.id) : [file!.id]
    const controller = new AbortController()
    active.current = { ids, controller }
    setActiveId(ids[0])
    reportProgress(ids, '正在读取材料…')
    imageBatch.forEach((image) => updateImage({ ...image, status: 'recognizing', error: undefined }))
    if (file) updateFile({ ...file, status: 'recognizing', error: undefined })

    /** 完成当前批次后写回最新列表，activeId 释放会驱动后续待识别项。 */
    const run = async (): Promise<void> => {
      try {
        if (imageBatch.length) {
          const progress = (message: string, liveOutput?: MaterialLiveOutput): void => reportProgress(ids, message, liveOutput)
          const evidence = imageBatch.length > 1
            ? await recognizeRequirementImages(imageBatch.map((item) => item.file), context, controller.signal, progress)
            : await recognizeRequirementImage(imageBatch[0].file, controller.signal, progress, context)
          if (!controller.signal.aborted) imageBatch.forEach((image) => {
            updateImage({ ...image, status: 'recognized', evidence, error: undefined })
          })
        } else if (file) {
          const evidence = await recognizeRequirementFile(file.file, file.kind, controller.signal, (message, liveOutput) => {
            reportProgress(ids, message, liveOutput)
          })
          if (!controller.signal.aborted) updateFile({ ...file, status: 'recognized', evidence, error: undefined })
        }
      } catch (reason) {
        if (!controller.signal.aborted) {
          const error = reason instanceof Error ? reason.message : '材料识别失败，请重试。'
          imageBatch.forEach((image) => updateImage({ ...image, status: 'failed', error }))
          if (file) updateFile({ ...file, status: 'failed', error })
        }
      } finally {
        if (active.current?.controller === controller) {
          active.current = undefined
          // 停止或移除在途项也触发队列复查，不能漏掉后续排队材料。
          setActiveId(undefined)
        }
        setProgress((previous) => {
          const next = { ...previous }
          ids.forEach((id) => { delete next[id] })
          return next
        })
        setLiveOutputs((previous) => {
          const next = { ...previous }
          ids.forEach((id) => { delete next[id] })
          return next
        })
      }
    }
    void run()
  }, [images, files, disabled, activeId, context])

  useEffect(() => () => {
    const current = active.current
    if (!current) return
    current.controller.abort()
    // 组件热更新或重挂时（外层表单仍保留草稿）不能把已中止的项遗留为永久「识别中」僵尸态，
    // 统一复位为 pending 以便重挂后自动续跑；若弹窗随后关闭，afterClose 会正常清空表单。
    imagesRef.current
      .filter((item) => current.ids.includes(item.id) && item.status === 'recognizing')
      .forEach((image) => updateImage({ ...image, status: 'pending', error: undefined }))
    filesRef.current
      .filter((item) => current.ids.includes(item.id) && item.status === 'recognizing')
      .forEach((file) => updateFile({ ...file, status: 'pending', error: undefined }))
  }, [])
  // 所有处于 pending 状态的材料都会由队列自动承接，统一展示「等待识别」。
  const queuedIds = [...images, ...files]
    .filter((item) => item.status === 'pending')
    .map((item) => item.id)
  return { progress, liveOutputs, queuedIds, start, stop, updateFile, removeImage, removeFile }
}
