import { describe, expect, it } from 'vitest'
import { render, renderHook, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ApiFailure, useApi } from '../lib/api'
import { ApiError, DataBadge, Loading, Unavailable } from '../components/ui'
import { mockApi } from './helpers'

describe('useApi', () => {
  it('returns data on success', async () => {
    mockApi({ '/api/x': { value: 1 } })
    const { result } = renderHook(() => useApi<{ value: number }>('/api/x'))
    await waitFor(() => expect(result.current.data).toEqual({ value: 1 }))
    expect(result.current.error).toBeNull()
    expect(result.current.fetchedAt).not.toBeNull()
  })

  it('reports an HTTP rejection with its status and detail, and no data', async () => {
    mockApi({ '/api/x': { __status: 400, detail: 'invalid symbol' } })
    const { result } = renderHook(() => useApi('/api/x'))
    await waitFor(() => expect(result.current.error).not.toBeNull())
    expect(result.current.error).toBeInstanceOf(ApiFailure)
    expect(result.current.error?.status).toBe(400)
    expect(result.current.error?.message).toBe('invalid symbol')
    expect(result.current.data).toBeNull()
  })

  it('reports an unreachable API as offline (status null)', async () => {
    mockApi({ '/api/x': 'NETWORK' })
    const { result } = renderHook(() => useApi('/api/x'))
    await waitFor(() => expect(result.current.error?.status).toBeNull())
    expect(result.current.data).toBeNull()
  })

  it('does not request anything without a path', () => {
    const { fn } = mockApi({})
    renderHook(() => useApi(null))
    expect(fn).not.toHaveBeenCalled()
  })
})

describe('state components', () => {
  it('ApiError distinguishes offline from rejected and retries', async () => {
    let retried = 0
    const { rerender } = render(<ApiError error={new ApiFailure('x', null)} onRetry={() => retried++} />)
    expect(screen.getByRole('alert')).toHaveTextContent('API offline')
    expect(screen.getByRole('alert')).toHaveTextContent('No values are shown')
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(retried).toBe(1)
    rerender(<ApiError error={new ApiFailure('invalid symbol', 400)} />)
    expect(screen.getByRole('alert')).toHaveTextContent('Request rejected')
    expect(screen.getByRole('alert')).toHaveTextContent('invalid symbol')
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('Loading is announced', () => {
    render(<Loading what="scans" />)
    expect(screen.getByRole('status')).toHaveTextContent('Loading scans')
  })

  it('Unavailable shows only its explanation', () => {
    render(<Unavailable title="Not implemented">No engine capability yet.</Unavailable>)
    expect(screen.getByTestId('unavailable')).toHaveTextContent('Not implemented')
    expect(screen.getByTestId('unavailable').textContent).not.toMatch(/\d/)
  })
})

describe('data labels', () => {
  it.each([
    ['LIVE', 'LIVE'],
    ['HISTORICAL REPLAY', 'HISTORICAL REPLAY'],
    ['SYNTHETIC', 'SYNTHETIC · NOT NSE DATA'],
    ['MOCK', 'MOCK · TEST DATA'],
    ['SYSTEM', 'SYSTEM'],
  ])('%s is shown as "%s" with an explanation', (label, text) => {
    render(<DataBadge label={label} />)
    const badge = screen.getByTestId('data-badge')
    expect(badge).toHaveTextContent(text)
    expect(badge).toHaveAttribute('data-label', label)
    expect(badge.getAttribute('title')).toBeTruthy()
  })

  it('a missing label falls back to SYSTEM, never LIVE', () => {
    render(<DataBadge label={undefined} />)
    expect(screen.getByTestId('data-badge')).toHaveTextContent('SYSTEM')
  })
})
