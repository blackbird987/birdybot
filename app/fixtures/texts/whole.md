The booklet can go to the printer on Monday, once you have picked a paper. All 48 pages are checked, and the price stays under what you had in mind.

> [!IMPORTANT]
> Which paper: **matt** at 212 euro, or **glossy** at 236? The printer holds both until Friday.

## What changed

The tide tables moved to the front, because that is what people look for first. The rest kept its order.

- The front half
  - tide tables for both harbours
  - the moon, one page for each season
- The back half
  - bridges and locks
    - with their opening times
  - an index

> [!NOTE]
> Every page number now matches the contents page. Three pages were off by one before.

## What it costs

| Paper | Each | 200 pieces |
| --- | ---: | ---: |
| Matt | 1.06 | 212 |
| Glossy | 1.18 | 236 |
| Recycled | 1.31 | 262 |

Delivery is in the price. A second print within a year costs a tenth less, as long as nothing changes in the pages.

## What to look out for

> [!WARNING]
> The bridge at the north lock closes for work in March. The page still has the old times, and the town has not said what the new ones are.

If the new times come after Monday, a loose sheet in the booklet is the cheapest way out.

## How it is made

The order of the parts is a list in the settings, so moving one is a change of one line:

```yaml booklet/parts.yaml
# The order they are printed in.
parts:
  - tables
  - moon
  - bridges
sheets: 12
```

And this builds it, with the page numbers done over each time:

```bash
make booklet PAPER="matt"
```

It takes about a minute. The result stands in `out/booklet.pdf`, next to a version for the screen with links in the contents page and pictures at half the size.

## What I tried first

A smaller letter would have saved four pages, but the tables were hard to read on a boat in the evening. I put it back.

## Where it stands

The earlier round about the cover is in thread 900000000000000301.
