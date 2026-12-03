export const MAX_MESSAGE_LENGTH = 2000

// Keep unsent text within this browser session, scoped to an account and a chat.
// Storage may be unavailable in private browsing or an embedded WebView.
export function draftKey(userId, friendId) {
  return `ailover.draft.v1:${userId}:${friendId}`
}

export function readDraft(storage, key) {
  try { return storage.getItem(key) || '' } catch { return '' }
}

export function saveDraft(storage, key, value) {
  try {
    if (value) storage.setItem(key, value)
    else storage.removeItem(key)
  } catch { /* An unavailable session store must never disable the composer. */ }
}

export function shouldSendOnEnter(event, composing = false) {
  return event.key === 'Enter' && !event.shiftKey && !event.isComposing
    && !composing && event.keyCode !== 229
}

export function removeFailedAttempt(history, generationId) {
  if (!generationId || !history.some(item => item.generationId === generationId && item.role === 'ai' && item.status === 'failed')) return history
  return history.filter(item => item.generationId !== generationId)
}
