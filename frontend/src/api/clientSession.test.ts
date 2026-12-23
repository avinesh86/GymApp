import { afterEach, describe, expect, it, vi } from 'vitest'
import axios, { AxiosError, type InternalAxiosRequestConfig } from 'axios'
import { apiClient } from './client'
import { useAuthStore } from '../store/auth'

const answer = (config: InternalAxiosRequestConfig, status: number) =>
  Promise.reject(new AxiosError('refused', undefined, config, null, { status, data: {}, config } as never))

afterEach(() => vi.restoreAllMocks())

describe('apiClient', () => {
  it.each([
    [401, true],
    [500, false],
  ])('after renewing the session, a %i signs out: %s', async (status, signsOut) => {
    const logout = vi.fn()
    useAuthStore.setState({ accessToken: 'old', refreshToken: 'r', logout })
    vi.spyOn(axios, 'post').mockResolvedValue({ data: { access: 'new', refresh: 'r2' } })
    let calls = 0
    apiClient.defaults.adapter = (config) => answer(config, ++calls === 1 ? 401 : status)

    await expect(apiClient.get('users/me/')).rejects.toBeTruthy()
    expect(calls).toBe(2)
    expect(logout).toHaveBeenCalledTimes(signsOut ? 1 : 0)
  })
})
