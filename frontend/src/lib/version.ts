import type { VersionInfo } from '@/types'
import { formatDateTime } from '@/lib/dateTime'

export function formatVersionLabel(versionInfo: VersionInfo | null): string {
  if (!versionInfo?.version) {
    return 'Version unavailable'
  }

  const shaLabel = versionInfo.git_sha ? versionInfo.git_sha.slice(0, 7) : null
  return [`v${versionInfo.version}`, shaLabel ? `#${shaLabel}` : null]
    .filter(Boolean)
    .join(' · ')
}

export function formatBuiltAt(builtAt?: string): string | null {
  if (!builtAt) return null

  const date = new Date(builtAt)
  if (Number.isNaN(date.getTime())) {
    return builtAt
  }

  return formatDateTime(date, {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}
