import { describe, it, expect } from 'vitest'
import { errorDetail } from './apiError'

const failed = (status: number, detail: unknown) => ({ response: { status, data: { detail } } })

describe('errorDetail', () => {
  it.each([
    ['plain text', 'Class cancelled.'],
    ['a message inside the detail', { detail: 'Class cancelled.' }],
    ['a field error', { timetable_event: ['Class cancelled.'] }],
  ])('finds the reason in %s', (_, detail) => {
    expect(errorDetail(failed(400, detail), 'Failed')).toBe('Class cancelled.')
  })

  it('falls back when there is nothing useful to show', () => {
    expect(errorDetail(failed(500, 'Internal server error.'), 'Failed')).toBe('Failed')
    expect(errorDetail(failed(400, {}), 'Failed')).toBe('Failed')
    expect(errorDetail(new Error('Network Error'), 'Failed')).toBe('Failed')
  })
})
