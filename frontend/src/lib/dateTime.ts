const APP_LOCALE = 'zh-TW'
export const APP_TIME_ZONE = 'Asia/Taipei'

const formatWithOptions = (
  value: Date | string,
  options: Intl.DateTimeFormatOptions,
) => {
  const date = value instanceof Date ? value : new Date(value)

  if (Number.isNaN(date.getTime())) {
    return typeof value === 'string' ? value : ''
  }

  return date.toLocaleString(APP_LOCALE, {
    timeZone: APP_TIME_ZONE,
    ...options,
  })
}

export function formatDateTime(
  value: Date | string,
  options: Intl.DateTimeFormatOptions = {},
) {
  return formatWithOptions(value, {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    ...options,
  })
}

export function formatDate(
  value: Date | string,
  options: Intl.DateTimeFormatOptions = {},
) {
  return formatWithOptions(value, {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    ...options,
  })
}

export function formatTime(
  value: Date | string,
  options: Intl.DateTimeFormatOptions = {},
) {
  return formatWithOptions(value, {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    ...options,
  })
}

export function formatDateForFileName(value: Date = new Date()) {
  const date = new Date(value.toLocaleString('en-US', { timeZone: APP_TIME_ZONE }))
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}
