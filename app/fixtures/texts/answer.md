**Every page has its number again, and the contents page points to the right ones.** The numbers were there all the time, but they were printed under the trim line.

### What was wrong

The footer sat 4 mm from the edge, and the printer cuts 5 mm. It is one line in `booklet/page.css`:

```diff booklet/page.css
 @page {
   size: A5;
-  margin-bottom: 4mm;
+  margin-bottom: 11mm;
 }
```

### What changed on paper

| Part | Pages before | Pages now |
| --- | ---: | ---: |
| Tide tables | 36 | 38 |
| Moon phases | 4 | 4 |
| Harbour and locks | 6 | 6 |
| **Total** | **46** | **48** |

48 pages is a multiple of four, so there is no empty page at the end any more. The order of the parts is a list in the settings:

```yaml booklet/parts.yaml
parts:
  - tables
  - moon
  - harbour
```

> The price goes up by 4 cents a piece for the two extra pages.

### Try it yourself

1. Build the booklet with `make booklet`
2. Open `out/booklet.pdf` and look at pages 12 and 13
   - 12 is on the left, with its number outside
   - 13 is on the right
