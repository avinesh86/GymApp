import { expect, test, type Locator, type Page } from '@playwright/test'
import { dialog, expectToast, goToSection, isoDay, OWNER, signIn } from './helpers'

/**
 * The search boxes on Staff and Invoices. Both used to send what was typed to
 * a server that ignored it, so the list never changed.
 *
 * Runs last: it gives the shared instructor login a staff profile, which the
 * earlier files rely on it not having. The next run's reset removes it, and
 * its invoices with it.
 */

const INSTRUCTOR = { email: 'e2e-instructor@example.com', password: OWNER.password }
/**
 * Not unique to the run, unlike other names: this login can only have one
 * profile, so a retry (which reruns this file from the top) must find it again.
 */
const NAME = 'E2E Searchable'
/** The numbers of the two invoices made below. */
const numbers: string[] = []

const staffCards = (page: Page) => page.locator('div.cursor-pointer')
const invoiceCards = (page: Page) =>
  page.locator('section').filter({ has: page.getByRole('heading', { name: 'All Invoices' }) })
    .locator('div.cursor-pointer')

/**
 * Checks the list settles on this one card.
 *
 * Counting is the point. The list empties for a moment while it reloads, so
 * "the other card has gone" is true for an instant even when the search does
 * nothing; "exactly one is left" is not.
 */
async function expectOnly(cards: Locator, text: string) {
  await expect(cards).toHaveCount(1)
  await expect(cards).toContainText(text)
}

/** Generates an empty draft for a period, as the instructor, and returns its number. */
async function generateInvoice(page: Page, from: Date, to: Date) {
  await goToSection(page, 'Invoices')
  await page.getByRole('button', { name: 'Generate Invoice' }).click()
  await page.getByLabel('Period start').fill(isoDay(from))
  await page.getByLabel('Period end').fill(isoDay(to))
  await dialog(page).getByRole('button', { name: 'Generate', exact: true }).click()
  // Generating opens the new invoice. Leave the list before reading a number,
  // or it could be another invoice's.
  await expect(page.getByPlaceholder('Search invoices...')).toBeHidden()
  const number = await page.getByText(/INV-\d{8}-[A-Z]{4}/).first().textContent()
  return number!.match(/INV-\d{8}-[A-Z]{4}/)![0]
}

test.describe.serial('search', () => {
  test('typing a name on Staff shows only the people who match', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Staff')

    // The instructor added in 03, so the list has loaded.
    await expect(staffCards(page).filter({ hasText: /E2E Instructor/ }).first()).toBeVisible()
    const me = staffCards(page).filter({ hasText: NAME })
    if ((await me.count()) === 0) {
      await page.getByRole('button', { name: /Add Staff/i }).first().click()
      await page.getByLabel('First Name').fill('E2E')
      await page.getByLabel('Last Name').fill('Searchable')
      await page.getByLabel('Email').fill(INSTRUCTOR.email)
      await page.getByLabel('Role').selectOption({ label: 'Instructor' })
      await page.getByRole('button', { name: 'Save', exact: true }).click()
      await expectToast(page, 'Staff member added')
    }

    // Both are listed until we search.
    await expect(me).toBeVisible()
    await expect(staffCards(page).filter({ hasText: /E2E Instructor/ }).first()).toBeVisible()

    await page.getByPlaceholder('Search staff...').fill('searchable')

    await expectOnly(staffCards(page), NAME)
  })

  test('an instructor finds their own invoice by its number', async ({ page }) => {
    await signIn(page, INSTRUCTOR)
    const today = new Date()
    const month = (offset: number, day: number) =>
      new Date(today.getFullYear(), today.getMonth() + offset, day)
    numbers.push(await generateInvoice(page, month(-2, 1), month(-1, 0)))
    numbers.push(await generateInvoice(page, month(-1, 1), month(0, 0)))
    expect(numbers[0]).not.toBe(numbers[1])

    await goToSection(page, 'Invoices')
    await expect(invoiceCards(page).filter({ hasText: numbers[0] })).toBeVisible()
    await expect(invoiceCards(page).filter({ hasText: numbers[1] })).toBeVisible()

    await page.getByPlaceholder('Search invoices...').fill(numbers[0])

    await expectOnly(invoiceCards(page), numbers[0])
  })

  test('the owner finds invoices by the instructor\'s name', async ({ page }) => {
    await signIn(page)
    await goToSection(page, 'Invoices')
    const search = page.getByPlaceholder('Search invoices...')

    await search.fill('nobody-by-this-name')
    await expect(page.getByText('No invoices match these filters')).toBeVisible()
    await expect(invoiceCards(page)).toHaveCount(0)

    await search.fill(NAME)
    await expect(invoiceCards(page)).toHaveCount(2)
    for (const number of numbers) {
      await expect(invoiceCards(page).filter({ hasText: number })).toContainText(NAME)
    }

    // And the way out of a search that finds nothing: the message's own button,
    // which comes after the one beside the filters.
    await search.fill('nobody-by-this-name')
    await expect(page.getByText('No invoices match these filters')).toBeVisible()
    await page.getByRole('button', { name: 'Clear Filters' }).last().click()
    await expect(search).toHaveValue('')
    await expect(invoiceCards(page).filter({ hasText: numbers[0] })).toBeVisible()
  })
})
