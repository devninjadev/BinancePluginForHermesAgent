import { COMPOSER_AREAS } from '@hermes/plugin-sdk'

const mention = '@binance'

export default {
  id: 'binance-market-data',
  name: 'Binance Market Data',
  register(ctx) {
    ctx.register({
      id: 'binance-mention',
      area: COMPOSER_AREAS.atCompletions,
      data: {
        provide(query) {
          return mention.slice(1).startsWith(query.toLowerCase())
            ? [{ insert: mention, display: mention, meta: 'Binance Spot for this message' }]
            : []
        },
      },
    })
  },
}
