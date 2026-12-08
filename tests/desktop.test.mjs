import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { SourceTextModule, SyntheticModule } from 'node:vm'

const atCompletions = 'composer.atCompletions'

async function completionProvider() {
  const sdk = new SyntheticModule(['COMPOSER_AREAS'], function () {
    this.setExport('COMPOSER_AREAS', { atCompletions })
  })
  const path = new URL('../desktop/plugin.js', import.meta.url)
  const plugin = new SourceTextModule(await readFile(path, 'utf8'))
  await plugin.link(name => {
    assert.equal(name, '@hermes/plugin-sdk')
    return sdk
  })
  await plugin.evaluate()
  assert.equal(plugin.namespace.default.id, 'binance-market-data')
  const contributions = []
  plugin.namespace.default.register({ register: node => contributions.push(node) })
  assert.equal(contributions.length, 1)
  const [completion] = contributions
  assert.equal(completion.area, atCompletions)
  return completion.data.provide
}

test('the Desktop @ picker inserts Binance into the draft', async () => {
  const provide = await completionProvider()
  for (const query of ['', 'bin', 'BINANCE']) {
    const [row] = provide(query)
    assert.equal(row.insert, '@binance')
    assert.match(row.meta, /this message/i)
  }
  assert.deepEqual(provide('image'), [])
  assert.deepEqual(provide('binance-lab'), [])
})
