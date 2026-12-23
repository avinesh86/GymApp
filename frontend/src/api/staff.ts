import apiClient from './client'
import type {
  PaginatedResponse,
  StaffMember,
  PayRate,
  Qualification,
  Capability,
  Availability,
} from '../types'

function unwrapList<T>(data: T[] | PaginatedResponse<T>): T[] {
  return Array.isArray(data) ? data : data.results
}

export interface StaffFilters {
  search?: string
  role?: string
  status?: string
  /** Class type the member can teach (capability). */
  class_type?: number
  /** Availability day of week: 0=Mon .. 6=Sun. */
  day?: number
  /** Pay rate type: per_class | per_head | blended | hourly | flat. */
  rate_type?: string
  /** Sort by name: 'name' (A-Z) or '-name' (Z-A). */
  ordering?: 'name' | '-name'
  page?: number
  page_size?: number
}

export async function listStaff(filters: StaffFilters = {}): Promise<PaginatedResponse<StaffMember>> {
  const response = await apiClient.get<PaginatedResponse<StaffMember>>('staff/', { params: filters })
  return response.data
}

export async function getStaff(id: number): Promise<StaffMember> {
  const response = await apiClient.get<StaffMember>(`staff/${id}/`)
  return response.data
}

/** `must_accept`: they have a login from another gym, so they join once they
 * accept by email. `invite_sent` is null when there was nothing to send. */
export type AddedStaff = StaffMember & { invite_sent: boolean | null; must_accept: boolean }

export async function createStaff(data: Partial<StaffMember>): Promise<AddedStaff> {
  const response = await apiClient.post<AddedStaff>('staff/', data)
  return response.data
}

export async function updateStaff(id: number, data: Partial<StaffMember>): Promise<StaffMember> {
  const response = await apiClient.patch<StaffMember>(`staff/${id}/`, data)
  return response.data
}

export async function deleteStaff(id: number): Promise<void> {
  await apiClient.delete(`staff/${id}/`)
}

// ─── Pay Rates ────────────────────────────────────────────────────────────────

export async function listPayRates(staffId: number): Promise<PayRate[]> {
  const response = await apiClient.get<PayRate[] | PaginatedResponse<PayRate>>(`staff/${staffId}/pay-rates/`)
  return unwrapList(response.data)
}

export async function createPayRate(staffId: number, data: Partial<PayRate>): Promise<PayRate> {
  const response = await apiClient.post<PayRate>(`staff/${staffId}/pay-rates/`, data)
  return response.data
}

export async function deletePayRate(staffId: number, rateId: number): Promise<void> {
  await apiClient.delete(`staff/${staffId}/pay-rates/${rateId}/`)
}

// ─── Qualifications ───────────────────────────────────────────────────────────

export async function listQualifications(staffId: number): Promise<Qualification[]> {
  const response = await apiClient.get<Qualification[] | PaginatedResponse<Qualification>>(`staff/${staffId}/qualifications/`)
  return unwrapList(response.data)
}

export async function createQualification(
  staffId: number,
  data: Partial<Qualification>
): Promise<Qualification> {
  const response = await apiClient.post<Qualification>(`staff/${staffId}/qualifications/`, data)
  return response.data
}

export async function deleteQualification(staffId: number, qualId: number): Promise<void> {
  await apiClient.delete(`staff/${staffId}/qualifications/${qualId}/`)
}

// ─── Capabilities ─────────────────────────────────────────────────────────────

export async function listCapabilities(staffId: number): Promise<Capability[]> {
  const response = await apiClient.get<Capability[] | PaginatedResponse<Capability>>(`staff/${staffId}/capabilities/`)
  return unwrapList(response.data)
}

export async function createCapability(staffId: number, data: Partial<Capability>): Promise<Capability> {
  const response = await apiClient.post<Capability>(`staff/${staffId}/capabilities/`, data)
  return response.data
}

export async function deleteCapability(staffId: number, capId: number): Promise<void> {
  await apiClient.delete(`staff/${staffId}/capabilities/${capId}/`)
}

// ─── Availability ─────────────────────────────────────────────────────────────

export async function listAvailability(staffId: number): Promise<Availability[]> {
  const response = await apiClient.get<Availability[] | PaginatedResponse<Availability>>(`staff/${staffId}/availability/`)
  return unwrapList(response.data)
}

export async function createAvailability(staffId: number, data: Partial<Availability>): Promise<Availability> {
  const response = await apiClient.post<Availability>(`staff/${staffId}/availability/`, data)
  return response.data
}

export async function deleteAvailability(staffId: number, slotId: number): Promise<void> {
  await apiClient.delete(`staff/${staffId}/availability/${slotId}/`)
}

// ─── Current Staff (self) ─────────────────────────────────────────────────────

export async function getMyStaffProfile(): Promise<StaffMember> {
  const response = await apiClient.get<StaffMember>('staff/me/')
  return response.data
}

/** A staff member's own edits. `staff/{id}/` is manager-only, so My Profile
 * saves here — the endpoint accepts contact details and nothing else. */
export async function updateMyStaffProfile(data: { phone?: string }): Promise<StaffMember> {
  const response = await apiClient.patch<StaffMember>('staff/me/', data)
  return response.data
}

// ─── Payment Details ──────────────────────────────────────────────────────────

export interface PaymentDetails {
  id?: number
  business_name: string
  bank_name: string
  account_name: string
  account_number: string
  sort_code: string
  payment_reference: string
  additional_notes: string
  /** URL of the saved logo. Read-only here — upload with `logo`. */
  business_logo?: string | null
}

/** The text fields of the form — what a save sends. */
export type PaymentDetailsInput = Omit<PaymentDetails, 'id' | 'business_logo'>

export async function getPaymentDetails(staffId: number): Promise<PaymentDetails> {
  const response = await apiClient.get<PaymentDetails>(`staff/${staffId}/payment-details/`)
  return response.data
}

export async function createOrUpdatePaymentDetails(
  staffId: number,
  data: Partial<PaymentDetailsInput>,
  logo?: File | null,
): Promise<PaymentDetails> {
  const url = `staff/${staffId}/payment-details/`
  if (logo) {
    // A file can't travel as JSON, so the whole form goes up as multipart.
    const formData = new FormData()
    Object.entries(data).forEach(([key, value]) => formData.append(key, value ?? ''))
    formData.append('business_logo', logo)
    const response = await apiClient.put<PaymentDetails>(url, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
    return response.data
  }
  const response = await apiClient.put<PaymentDetails>(url, data)
  return response.data
}

// ─── Pay Rate Overrides ───────────────────────────────────────────────────────

export interface PayRateOverride {
  id?: number
  class_type: number | null
  site: number | null
  rate_type?: 'per_class' | 'per_head' | 'blended'
  amount: string
  per_head_rate?: string
  effective_from: string
  effective_to: string | null
}

export async function listPayRateOverrides(staffId: number): Promise<PayRateOverride[]> {
  const response = await apiClient.get<PayRateOverride[] | PaginatedResponse<PayRateOverride>>(
    `staff/${staffId}/pay-rate-overrides/`
  )
  return unwrapList(response.data)
}

export async function createPayRateOverride(
  staffId: number,
  data: Omit<PayRateOverride, 'id'>
): Promise<PayRateOverride> {
  const response = await apiClient.post<PayRateOverride>(
    `staff/${staffId}/pay-rate-overrides/`,
    data
  )
  return response.data
}

export async function deletePayRateOverride(staffId: number, overrideId: number): Promise<void> {
  await apiClient.delete(`staff/${staffId}/pay-rate-overrides/${overrideId}/`)
}

// ─── Class rates (pay per class type, on the Classes tab) ─────────────────────

export type ClassRateType = 'per_class' | 'per_head' | 'blended'

export interface ClassRate {
  rate_type: ClassRateType
  amount: string
  per_head_rate: string
  effective_from: string
}

export interface ClassRateRow {
  class_type: number
  class_type_name: string
  /** The rate going forward, or null when the default pay rate applies. */
  rate: ClassRate | null
}

export interface ClassRateChange {
  class_type: number
  /** null clears the class rate, so the default pay rate applies. */
  rate_type: ClassRateType | null
  amount?: string
  per_head_rate?: string
}

export async function listClassRates(staffId: number): Promise<ClassRateRow[]> {
  const response = await apiClient.get<{ rates: ClassRateRow[] }>(`staff/${staffId}/class-rates/`)
  return response.data.rates
}

export async function saveClassRates(
  staffId: number,
  rates: ClassRateChange[],
  effectiveFrom: string,
): Promise<{ rates: ClassRateRow[]; drafts_repriced: number }> {
  const response = await apiClient.post<{ rates: ClassRateRow[]; drafts_repriced: number }>(
    `staff/${staffId}/class-rates/`,
    { rates, effective_from: effectiveFrom },
  )
  return response.data
}

export async function updatePayRate(
  staffId: number,
  rateId: number,
  data: Partial<PayRate>
): Promise<PayRate> {
  const response = await apiClient.patch<PayRate>(`staff/${staffId}/pay-rates/${rateId}/`, data)
  return response.data
}
