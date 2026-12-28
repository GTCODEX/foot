# Coverage: every eSoccer competition, not just GT

## The 15 competitions in the registry
Discovered from the SportyBet feed, refreshed every 30 minutes, feed wins over cache.

| Competition | Settled | Avg total | Half-lines posted |
|---|---|---|---|
| GT Leagues | 23 | 3.96 | 1.5 2.5 3.5 4.5 (integers too) |
| eAdriatic League | 8 | 6.88 | 5.5 6.5 7.5 |
| Esoccer H2H GG League | 4 | 2.75 | 0.5 1.5 only |
| Serie A | 2 | 6.00 | 4.5 5.5 6.5 |
| Premier League | 2 | 5.00 | 5.5 6.5 |
| LaLiga 2x6 | 1 | 12.00 | 7.5 9.5 |
| World Cup A | 1 | 10.00 | 5.5 6.5 |
| Volta Champions League A | 1 | 3.00 | 4.5 5.5 |
| Portugal Primera | 1 | 5.00 | not posted |
| Club World Cup, Champions League B, Europa League, MLS, Premier League 2x6, Volta World Cup B | 0 | pending | see `By competition` tab |

## Three rules that came out of the expansion

1. **Never price a live match off its own in-play line.** That line contains the
   current score; the pre-match 1X2 does not. Live rows publish no totals price.
2. **Never pool scoring rates across competitions.** 2.75 goals a game in Esoccer
   H2H, 12 in LaLiga 2x6. Each competition passes its own prior (realised mean, or
   book median line + 0.5 when there are fewer than 3 results) into the fit on log mu,
   weight 1.5.
3. **Never stake a competition before it has proven itself.** 8 settled
   walk-forward calls and positive P&L, otherwise `watch` with the numbers attached.

## The honest correction
The unregularised cross-market method scored 0.6858 log loss and +0.47u. Once the
per-competition prior is enforced - the same rule production uses - it scores 1.0447
and -0.20u. The earlier profit was an identification artifact: the model was winning by
being badly identified, producing 97-150% "edges". The market's own log loss on the
same cases is 0.7086, so today the book forecasts totals better than the model does,
and the model's job is to say which fixtures it cannot read rather than to manufacture
a number for them.
