# No-code widgets: KWGT or Termux:Widget

## KWGT
1. Install **KWGT** (+ KWGT Pro for web formulas). Add a KWGT widget to the home screen and open the editor.
2. Add a *Text* item with this formula (replace host + token):

```
$wg("http://192.168.1.10:8080/widget/summary?token=YOURTOKEN", json, .text)$
```

3. Single coin: `$wg("http://HOST:8080/widget/coin?symbol=BTC&token=TOKEN", json, .p)$`  
   24h change: `$wg("http://HOST:8080/widget/coin?symbol=BTC&token=TOKEN", json, .c)$%`  
   First signal: `$wg("http://HOST:8080/widget/signals?limit=1&token=TOKEN", json, .items[0].s)$`
4. KWGT re-downloads roughly every 15 minutes (or on a touch "refresh" action).

## Termux:Widget
`scripts/termux-install.sh` creates `~/.shortcuts/kcex-summary` and `~/.shortcuts/kcex-start`.
Add the *Termux:Widget* widget and tap a shortcut: the summary is shown as a notification.
