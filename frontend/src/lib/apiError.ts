/** The first piece of text in an error body. Validation errors arrive nested,
 *  as `{ detail: { some_field: ["Why"] } }`. */
function firstText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value === null || typeof value !== 'object') return ''
  for (const inner of Object.values(value)) {
    const text = firstText(inner)
    if (text) return text
  }
  return ''
}

/** The server's own explanation of a failed request, or `fallback` without one. */
export function errorDetail(error: unknown, fallback: string): string {
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } })?.response
  // A server fault has nothing to say to the person using the app.
  if (!response || (response.status ?? 0) >= 500) return fallback
  return firstText(response.data?.detail) || fallback
}
