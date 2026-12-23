import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { CoverBoardPage } from './CoverBoardPage'
import { acceptCoverOffer, denyCoverRequest, listCoverRequests } from '../../api/cover'

vi.mock('../../api/cover')
vi.mock('./UncoveredClassesPanel', () => ({ UncoveredClassesPanel: () => null }))
vi.mock('./CreateCoverRequestModal', () => ({ CreateCoverRequestModal: () => null }))

const request = {
  id: 3, status: 'pending_approval', urgency: 'high', bonus_amount: '20.00', bonus_approved: true,
  original_instructor_name: 'Alex Away', notes: '', offers: [], created_at: '2026-06-01T00:00:00Z',
  event_detail: {
    id: 7, class_type_name: 'Spin', instructor_name: 'Alex Away', site_name: 'Main', date: '2026-06-09', start_time: '08:00', end_time: '09:00',
    start_datetime: '2026-06-08T20:00:00Z', end_datetime: '2026-06-08T21:00:00Z',
  },
}

function renderBoard(overrides = {}) {
  vi.mocked(listCoverRequests).mockResolvedValue([{ ...request, ...overrides }] as never)
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><CoverBoardPage /></MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => vi.clearAllMocks())

describe('CoverBoardPage', () => {
  it('says what denying does before doing it', async () => {
    vi.mocked(denyCoverRequest).mockResolvedValue({} as never)
    renderBoard()
    await userEvent.click(await screen.findByRole('button', { name: 'Deny' }))
    expect(denyCoverRequest).not.toHaveBeenCalled()
    expect(screen.getByText(/Alex Away will be taken off/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Deny request' }))
    await waitFor(() => expect(denyCoverRequest).toHaveBeenCalledWith(3, ''))
  })

  it.each([
    ['names who is on the class now, not who was first', { instructor_name: 'Bea Cover' }, {}, /Bea Cover will be taken off/],
    ['says so when nobody is on it', { instructor_name: null }, {}, /already has no instructor/],
    ['says so when it is covered', { instructor_name: 'Bea Cover' }, { already_covered: true }, /Bea Cover is already covering/],
  ])('%s', async (_, detail, overrides, message) => {
    renderBoard({ ...overrides, event_detail: { ...request.event_detail, ...detail } })
    await userEvent.click(await screen.findByRole('button', { name: 'Deny' }))
    expect(screen.getByText(message)).toBeInTheDocument()
  })

  it('adds the bonus for a finished class only when ticked', async () => {
    vi.mocked(acceptCoverOffer).mockResolvedValue({} as never)
    renderBoard({ status: 'offered', offers: [{ id: 9, instructor_name: 'Cam Cover', status: 'pending' }] })
    await userEvent.click(await screen.findByRole('button', { name: /details/i }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'Add the $20.00 cover bonus' }))
    await userEvent.click(screen.getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(acceptCoverOffer).toHaveBeenCalledWith(3, 9, true))
  })

  it('does not advertise a bonus that was left off', async () => {
    renderBoard({ status: 'accepted', bonus_approved: false })
    expect(await screen.findByText('$20.00 bonus not added')).toBeInTheDocument()
  })
})
