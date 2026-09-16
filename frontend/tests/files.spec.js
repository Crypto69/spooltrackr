// Files page end-to-end against a running backend (fresh DB) on :8000.
//   cd frontend && npx playwright test tests/files.spec.js
import { test, expect } from '@playwright/test'

test.describe.configure({ mode: 'serial' })

const HASH_A = 'a'.repeat(64)
const HASH_B = 'b'.repeat(64)
const PNG_1x1 = Buffer.from(
  '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da6360000002000154a24f5d0000000049454e44ae426082',
  'hex',
)
const ROOTS = ['/Users/pw/Downloads', '/Volumes/Rugged']

function loc(path, extra = {}) {
  const filename = path.split('/').pop()
  const folder = path.slice(0, -(filename.length + 1))
  return {
    path, filename, folder,
    volume: path.startsWith('/Volumes/') ? '/' + path.split('/').slice(1, 3).join('/') : '~',
    size_bytes: 123456,
    mtime: '2026-08-30T11:30:02+00:00',
    date_added: '2026-08-30T11:30:02+00:00',
    ...extra,
  }
}

test.beforeAll(async ({ request }) => {
  const scan = await (await request.post('/api/library/scans', { data: { host: 'pw', roots: ROOTS } })).json()
  const files = await request.post(`/api/library/scans/${scan.id}/files`, {
    data: {
      files: [
        {
          hash: HASH_A, kind: '3mf', size_bytes: 123456, triangles: 48212, bbox_mm: [40.1, 22.0, 17.6],
          display_name: 'servo bracket Y', meta: { application: 'BambuStudio-02.08', plates: 1, sliced: false },
          locations: [
            loc('/Users/pw/Downloads/servo bracket Y.3mf', { where_from: 'https://makerworld.com/models/1' }),
            loc('/Volumes/Rugged/REA back up/servo bracket Y.3mf'),
          ],
        },
        {
          hash: HASH_B, kind: 'stl', size_bytes: 8123456, triangles: 162000, bbox_mm: [80.0, 40.2, 12.0],
          display_name: 'top arm 1', meta: {},
          locations: [loc('/Users/pw/Downloads/top arm 1.stl', { size_bytes: 8123456 })],
        },
      ],
    },
  })
  expect(files.ok()).toBeTruthy()
  const thumb = await request.put(`/api/library/thumbs/${HASH_A}`, { data: PNG_1x1, headers: { 'content-type': 'image/png' } })
  expect(thumb.ok()).toBeTruthy()
  const fin = await request.post(`/api/library/scans/${scan.id}/finish`, { data: { roots_scanned: ROOTS } })
  expect(fin.ok()).toBeTruthy()
})

const cards = (page) => page.locator('[data-test^="file-"]')

test('files page lists the seeded files', async ({ page }) => {
  await page.goto('/files')
  await expect(page.getByRole('heading', { name: 'Files' })).toBeVisible()
  await expect(cards(page)).toHaveCount(2)
  await expect(page.getByText(/2 files · 1 STL · 1 3MF/)).toBeVisible()
  const servo = cards(page).filter({ hasText: 'servo bracket Y' })
  await expect(servo).toContainText('×2')
  await expect(servo).toContainText('3MF')
  await expect(servo.locator('img')).toHaveCount(1)
  const arm = cards(page).filter({ hasText: 'top arm 1' })
  await expect(arm).toContainText('8.1 MB')
  await expect(arm).toContainText('162k △')
  await expect(arm).toContainText('~/Downloads')
})

test('search and kind filters', async ({ page }) => {
  await page.goto('/files')
  await expect(cards(page)).toHaveCount(2)
  await page.locator('[data-test=files-search]').fill('servo')
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('servo bracket')
  await page.locator('[data-test=files-search]').fill('')
  await expect(cards(page)).toHaveCount(2)
  await page.locator('[data-test=files-kind]').selectOption('stl')
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('top arm')
  await page.locator('[data-test=files-kind]').selectOption('')
  await page.locator('[data-test=files-search]').fill('makerworld')
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('servo bracket')
  await page.locator('[data-test=files-search]').fill('zzz-nothing')
  await expect(page.getByText('No files match.')).toBeVisible()
})

test('card opens a detail modal with both paths and copy', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await page.goto('/files')
  await cards(page).filter({ hasText: 'servo bracket Y' }).click()
  const modal = page.getByRole('dialog')
  await expect(modal).toBeVisible()
  await expect(modal.getByText('/Users/pw/Downloads/servo bracket Y.3mf')).toBeVisible()
  await expect(modal.getByText('/Volumes/Rugged/REA back up/servo bracket Y.3mf')).toBeVisible()
  await expect(modal.getByRole('link', { name: /makerworld/ })).toHaveAttribute('href', 'https://makerworld.com/models/1')
  await expect(modal.getByText('40.1 × 22.0 × 17.6 mm')).toBeVisible()
  await expect(modal.getByRole('button', { name: 'Copy all' })).toBeVisible()
  await expect(modal.locator('[data-test=copy-path]')).toHaveCount(2)
  await modal.locator('[data-test=copy-path]').first().click()
  await expect(page.getByText('Path copied')).toBeVisible()
  await modal.getByRole('button', { name: 'Close' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

test('scan pill follows progress events and hides on finish', async ({ page, request }) => {
  await page.goto('/files')
  await expect(cards(page)).toHaveCount(2)
  await expect(page.locator('[data-test=library-scan]')).toHaveCount(0)
  const scan = await (await request.post('/api/library/scans', { data: { host: 'pw', roots: ['/Users/pw/Downloads'] } })).json()
  await request.post(`/api/library/scans/${scan.id}/progress`, { data: { phase: 'render', done: 3, total: 10, current: 'x.stl' } })
  const pill = page.locator('[data-test=library-scan]')
  await expect(pill).toBeVisible()
  await expect(pill).toContainText('3/10')
  await expect(pill).toContainText('rendering x.stl')
  // This scan only re-saw the servo file, so `top arm 1` (under the scanned root) goes missing.
  await request.post(`/api/library/scans/${scan.id}/files`, {
    data: { files: [{ hash: HASH_A, kind: '3mf', size_bytes: 123456, display_name: 'servo bracket Y', locations: [loc('/Users/pw/Downloads/servo bracket Y.3mf', { where_from: 'https://makerworld.com/models/1' })] }] },
  })
  await request.post(`/api/library/scans/${scan.id}/finish`, { data: { roots_scanned: ['/Users/pw/Downloads'] } })
  await expect(pill).toHaveCount(0)
  await expect(page.getByText(/File scan finished/)).toBeVisible()
})

test('show missing reveals the file the last scan did not see', async ({ page }) => {
  await page.goto('/files')
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('servo bracket')
  await page.locator('[data-test=files-missing]').check()
  await expect(cards(page)).toHaveCount(2)
  const arm = cards(page).filter({ hasText: 'top arm 1' })
  await expect(arm).toContainText('Missing')
  await arm.click()
  await expect(page.getByRole('dialog').locator('.badge.fail')).toContainText('Missing')
})
