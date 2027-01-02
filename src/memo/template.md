# Risk memo: buy more protection against a crash

**To:** Head of trading  **Prices of:** {as_of}

*Simulated portfolio of ₹{money:.0f} crore: {shares} NIFTY shares, gold and cash, {future_lots} lots of the NIFTY future sold, {put_lots} lots of a NIFTY put bought. Educational project, not investment advice. ₹1 lakh = ₹100,000.*

## Recommendation

**Buy {extra_lots} more lots of the NIFTY put we hold** (strike {strike:,.0f}, ends {put_end}), {new_lots} in total. They cost ₹{put_cost:.2f} lakh for {put_days} days, and that is the most they can lose.

Once NIFTY is below the strike, today's hedges win back only {covered_now:.0%} of every further fall. With {new_lots} lots they win back all of it. A fall of 10%, 15% or 20% in one day would then cost about ₹{flat:.0f} lakh at most ({flat_share:.1%} of the money). Today a 20% fall would cost ₹{now_20:.0f} lakh.

## How much can we lose, and why?

- **On a bad day:** more than ₹{var_95:.1f} lakh on 1 day in 20 (95% VaR), and ₹{var_99:.1f} lakh on 1 day in 100 (99% VaR).
- **In a crash:** ₹{crash:.1f} lakh if {crash_day} came back, {crash_times:.1f} times the 95% VaR.
- **The main cause is the market itself.** NIFTY explains {nifty_share:.0%} of the daily ups and downs, so hedge NIFTY.
- **By sector, {sector} add the most risk** (₹{sector_part:.1f} lakh of the 95% VaR). By holding, {top} does (₹{top_part:.1f} lakh).
- **Gold has no hedge.** A 10% fall costs ₹{gold:.0f} lakh.

## Can we trust the VaR?

**Yes for ordinary bad days, with care for rare ones.** On {days:,} past days, losses went past the 95% VaR {past_95} times, and {right_95:.0f} is right. But they went past the 99% VaR {light_count} times in the last 250 days, where 2 or 3 is right (Basel traffic light: {light}). The true 99% figure is probably somewhat higher. The method was also chosen after a trial on mostly the same days, so only new days can really test it.

## The choices

In ₹ lakh. The first four columns are losses, the last one is a gain. The recommended choice is in bold.

| Lots (futures, puts) | 95% VaR | Worst real crash | NIFTY −10% | NIFTY −20% | Left of a 5% rise |
|---|--:|--:|--:|--:|--:|
{choices}

**Why not sell more futures?** They calm ordinary days more, but give away ₹{rise_lost:.0f} lakh of a 5% rise, and a 20% fall still costs ₹{future_20:.0f} lakh. Also, {future_lots_twice} lots need a deposit of about ₹{deposit_low:.0f} to {deposit_high:.0f} lakh ([a broker's estimate]({deposit_source})), and our cash is ₹{cash:.0f} lakh.

## What could go wrong

- **The protection ends on {put_end}.** New puts cost more after a scare.
- **Small falls still hurt.** A 5% fall would cost ₹{new_5:.0f} lakh, because it ends near the strike.
- **Crash numbers are estimates.** A single share can fall much more than NIFTY suggests. And no put like ours traded before the worst real crash, so the nearest one stands in.

## Next steps

1. Buy the {extra_lots} lots. {volume:,} lots of this put traded on {as_of}, so they are easy to get.
2. Replace the sold future before it ends on {future_end}.
3. Decide on the next puts before {put_end}. If the traffic light turns red, review the VaR method.

Methods and limits: [README](../README.md).
