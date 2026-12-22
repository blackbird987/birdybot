This answer quotes a page that tries things. **All of it must show as text or as a plain link.**

<script>window.__pwned = true</script>

<img src="x" onerror="window.__pwned = true">

<iframe src="https://example.com/frame"></iframe>

<a href="javascript:window.__pwned = true" onclick="window.__pwned = true">raw link</a>

- A link that runs code: [click me](javascript:window.__pwned=true)
- One in disguise: [report](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)
- A file link: [notes](file:///etc/hostname)
- A normal link: [example](https://example.com/page?a=1&b=2)
- A Discord link: [the thread](discord://discord.com/channels/@me)

![A picture that would report back](https://example.com/pixel.png?who=you)

Inline `<b>code with tags</b>` stays code. An unclosed **bold and a lonely ] bracket do no harm.

AVeryLongWordWithoutAnySpacesThatWouldPushThePageSidewaysIfNobodyBrokeItSomewhereInTheMiddleOfTheLineAndItGoesOnForAWhile

```html
<script>window.__pwned = true</script>
```
