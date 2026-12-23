import apiClient, { LONG_REQUEST_TIMEOUT_MS } from './client'
import type { Invoice, PaginatedResponse } from '../types'

export interface InvoiceFilters {
  status?: string | string[]
  search?: string
  page?: number
  page_size?: number
}

export async function listInvoices(
  filters: InvoiceFilters = {}
): Promise<PaginatedResponse<Invoice>> {
  const response = await apiClient.get<PaginatedResponse<Invoice>>('invoices/', {
    params: filters,
    paramsSerializer: { indexes: null },
  })
  return response.data
}

export async function getInvoice(id: number): Promise<Invoice> {
  const response = await apiClient.get<Invoice>(`invoices/${id}/`)
  return response.data
}

/** `confirmedDuplicates`: ids of the invoice's duplicate_classes the manager
 * was shown and confirmed. The server refuses (409) if any are missing. */
export async function approveInvoice(id: number, confirmedDuplicates: number[] = []): Promise<Invoice> {
  const response = await apiClient.post<Invoice>(`invoices/${id}/approve/`, {
    confirmed_duplicates: confirmedDuplicates,
  })
  return response.data
}

export async function rejectInvoice(id: number, notes: string): Promise<Invoice> {
  const response = await apiClient.post<Invoice>(`invoices/${id}/reject/`, { notes })
  return response.data
}

export async function downloadInvoicePdf(id: number): Promise<Blob> {
  const response = await apiClient.get(`invoices/${id}/pdf/`, {
    responseType: 'blob',
    timeout: LONG_REQUEST_TIMEOUT_MS,
  })
  return response.data
}

export async function submitInvoice(id: number): Promise<Invoice> {
  const response = await apiClient.post<Invoice>(`invoices/${id}/submit/`)
  return response.data
}

export async function generateInvoice(data: {
  period_start: string
  period_end: string
  instructor_id?: number
}): Promise<Invoice> {
  const response = await apiClient.post<Invoice>('invoices/generate/', data)
  return response.data
}

export async function markInvoicePaid(
  id: number,
  data: { payment_date?: string; payment_reference?: string } = {}
): Promise<Invoice> {
  const response = await apiClient.post<Invoice>(`invoices/${id}/mark-paid/`, data)
  return response.data
}

export async function updateInvoiceLineItem(
  invoiceId: number,
  lineItemId: number,
  data: { quantity?: string; rate?: string; description?: string }
): Promise<unknown> {
  const response = await apiClient.patch(`invoices/${invoiceId}/line-items/${lineItemId}/`, data)
  return response.data
}
