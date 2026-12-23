import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { AcceptCoverPage } from './AcceptCoverPage'
import { acceptCoverByCode } from '../../api/cover'

vi.mock('../../api/cover', () => ({ acceptCoverByCode: vi.fn() }))

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/cover/accept/ABC']}>
      <Routes><Route path="/cover/accept/:code" element={<AcceptCoverPage />} /></Routes>
    </MemoryRouter>,
  )
}

describe('AcceptCoverPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it.each([
    ['cancelled', 'Cover no longer needed'],
    ['yours', "You're teaching this class"],
    ['filled', 'Slot already filled'],
    ['ended', 'This class has finished'],
    ['expired', 'This offer has expired'],
    ['already_accepted', 'Already accepted'],
    [undefined, 'This link no longer works'],
  ])('explains a link that is %s', async (reason, title) => {
    vi.mocked(acceptCoverByCode).mockRejectedValue({ response: { status: 404, data: { reason } } })
    renderPage()
    expect(await screen.findByRole('heading', { name: title })).toBeInTheDocument()
    expect(screen.queryByText("You're confirmed!")).not.toBeInTheDocument()
  })
})
