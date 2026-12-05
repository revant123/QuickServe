// macOS and Windows disks ignore case in file names; Linux (CI, Docker) does not.
// Two files whose import paths differ only by case (Art.tsx and art.ts, both
// imported as './Art' or './art') build on Linux and break on a Mac, because
// the resolver tries Art.ts before Art.tsx and the disk hands back art.ts.

// Every source file, listed by Vite at test time (nothing is loaded).
const files = Object.keys(import.meta.glob(['./**/*.{ts,tsx,js,jsx,css}', '!./**/*.d.ts']))

describe('file names', () => {
  it('sees the source files', () => {
    expect(files).toContain('./main.tsx')
  })

  it('no two source files differ only by case', () => {
    const seen = new Map<string, string>()
    const clashes: string[] = []
    for (const file of files) {
      const importPath = file.replace(/\.(tsx?|jsx?|css)$/, '')
      const other = seen.get(importPath.toLowerCase())
      if (other !== undefined && other !== importPath) clashes.push(`${other} / ${importPath}`)
      seen.set(importPath.toLowerCase(), importPath)
    }
    expect(clashes).toEqual([])
  })
})
