# Risk memo: buy more protection against a crash

**To:** Head of trading  **Prices of:** 24 December 2026

*Simulated portfolio of ₹10 crore: 15 NIFTY shares, gold and cash, 10 lots of the NIFTY future sold, 20 lots of a NIFTY put bought. Educational project, not investment advice. ₹1 lakh = ₹100,000.*

## Recommendation

**Buy 20 more lots of the NIFTY put we hold** (strike 24,000, ends 25 January 2027), 40 in total. They cost ₹0.50 lakh for 32 days, and that is the most they can lose.

Once NIFTY is below the strike, today's hedges win back only 62% of every further fall. With 40 lots they win back all of it. A fall of 10%, 15% or 20% in one day would then cost about ₹36 lakh at most (3.6% of the money). Today a 20% fall would cost ₹81 lakh.

## How much can we lose, and why?

- **On a bad day:** more than ₹9.3 lakh on 1 day in 20 (95% VaR), and ₹14.4 lakh on 1 day in 100 (99% VaR).
- **In a crash:** ₹64.1 lakh if 23 March 2020 (Covid lockdown) came back, 6.9 times the 95% VaR.
- **The main cause is the market itself.** NIFTY explains 88% of the daily ups and downs, so hedge NIFTY.
- **Banks are the largest sector** (₹3.2 lakh of the 95% VaR). RELIANCE is the largest holding (₹1.4 lakh).
- **Gold has no hedge.** A 10% fall costs ₹10 lakh.

## Can we trust the VaR?

**Yes for ordinary bad days, with care for rare ones.** On 1,006 past days, losses went past the 95% VaR 52 times, and 50 is right. But they went past the 99% VaR 6 times in the last 250 days, where 2 or 3 is right (Basel traffic light: yellow). The true 99% figure is probably somewhat higher. The method was also chosen after a trial on mostly the same days, so only new days can really test it.

## The choices

In ₹ lakh. The first four columns are losses, the last one is a gain. The recommended choice is in bold.

| Lots (futures, puts) | 95% VaR | Worst real crash | NIFTY −10% | NIFTY −20% | Left of a 5% rise |
|---|--:|--:|--:|--:|--:|
| None (0, 0) | 11.6 | 107.5 | 80.2 | 160.4 | 40.1 |
| Today (10, 20) | 9.3 | 64.1 | 49.9 | 80.7 | 31.4 |
| Twice the future (20, 20) | 7.4 | 42.6 | 33.5 | 47.8 | 23.2 |
| **Twice the put (10, 40)** | **8.8** | **42.2** | **36.0** | **33.8** | **30.9** |
| Twice both (20, 40) | 6.9 | 20.7 | 19.6 | 0.9 | 22.7 |

**Why not sell more futures?** They calm ordinary days more, but give away ₹8 lakh of a 5% rise, and a 20% fall still costs ₹48 lakh. Also, 20 lots need a deposit of about ₹33 to 39 lakh ([a broker's estimate](https://aliceblueonline.com/blog/fo-margin-requirements-india-2026)), and our cash is ₹50 lakh.

## What could go wrong

- **The protection ends on 25 January 2027.** New puts cost more after a scare.
- **Small falls still hurt.** A 5% fall would cost ₹26 lakh, because it ends near the strike.
- **Crash numbers are estimates.** A single share can fall much more than NIFTY suggests. And no put like ours traded before the worst real crash, so the nearest one stands in.

## Next steps

1. Buy the 20 lots. 26,799 lots of this put traded on 24 December 2026, so they are easy to get.
2. Replace the sold future before it ends on 29 December 2026.
3. Decide on the next puts before 25 January 2027. If the traffic light turns red, review the VaR method.

Methods and limits: [README](../README.md).
