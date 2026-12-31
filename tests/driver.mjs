export const { chromium, webkit } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
