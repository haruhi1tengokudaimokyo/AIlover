export const MAX_MESSAGE_LENGTH: number
export function draftKey(userId: number | string, friendId: number | string): string
export function readDraft(storage: Pick<Storage, 'getItem'>, key: string): string
export function saveDraft(storage: Pick<Storage, 'setItem' | 'removeItem'>, key: string, value: string): void
export function shouldSendOnEnter(event: Pick<KeyboardEvent, 'key' | 'shiftKey' | 'isComposing' | 'keyCode'>, composing?: boolean): boolean
export function removeFailedAttempt<T extends { generationId?: string; role: string; status?: string }>(history: T[], generationId?: string): T[]
