import test from 'node:test'
import assert from 'node:assert/strict'
import { draftKey, readDraft, saveDraft, shouldSendOnEnter, removeFailedAttempt } from '../src/js/utils/composer.js'

test('drafts survive remounts and stay separate between characters and accounts', () => {
  const values = new Map()
  const store = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) }
  const first = draftKey(1, 20)
  saveDraft(store, first, '我想告诉你\n今天的事情')
  assert.equal(readDraft(store, first), '我想告诉你\n今天的事情')
  assert.equal(readDraft(store, draftKey(1, 21)), '')
  assert.equal(readDraft(store, draftKey(2, 20)), '')
  saveDraft(store, first, '')
  assert.equal(readDraft(store, first), '')
})

test('unavailable browser storage does not prevent typing or sending', () => {
  const store = { getItem() { throw Error('denied') }, setItem() { throw Error('quota') }, removeItem() { throw Error('denied') } }
  assert.equal(readDraft(store, 'x'), '')
  assert.doesNotThrow(() => saveDraft(store, 'x', 'hello'))
  assert.doesNotThrow(() => saveDraft(store, 'x', ''))
})

test('Chinese composition confirmation and Shift+Enter never submit a message', () => {
  assert.equal(shouldSendOnEnter({ key: 'Enter' }), true)
  assert.equal(shouldSendOnEnter({ key: 'Enter', shiftKey: true }), false)
  assert.equal(shouldSendOnEnter({ key: 'Enter', isComposing: true }), false)
  assert.equal(shouldSendOnEnter({ key: 'Enter', keyCode: 229 }), false)
  assert.equal(shouldSendOnEnter({ key: 'Enter' }, true), false)
  assert.equal(shouldSendOnEnter({ key: 'a' }), false)
})

test('retry replaces only its failed optimistic pair, preserving other messages', () => {
  const messages = [
    { id: 'old', role: 'ai', content: '既有记录' },
    { id: 'u', role: 'user', generationId: 'failed' },
    { id: 'a', role: 'ai', generationId: 'failed', status: 'failed' },
    { id: 'done', role: 'ai', generationId: 'done', status: 'done' },
  ]
  assert.deepEqual(removeFailedAttempt(messages, 'failed').map(m => m.id), ['old', 'done'])
  assert.strictEqual(removeFailedAttempt(messages, 'done'), messages)
  assert.strictEqual(removeFailedAttempt(messages, undefined), messages)
  assert.equal(messages.length, 4)
})
