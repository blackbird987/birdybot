**Charts now use the offset of the day they show.** A chart of 24 October reads summer time, one of 26 October reads winter time, and the day of the change itself has its 25 hours.

The lookup is one small function, and all three chart sizes use it:

```python
def offset_on(day: date, zone: ZoneInfo) -> timedelta:
    """The zone's offset at noon, so the night of a clock change is never hit."""
    noon = datetime.combine(day, time(12), tzinfo=zone)
    return noon.utcoffset() or timedelta(0)
```

The test compares a whole year against the published table. This is the command, in one line:

```bash
python -m tides.check --station westkade --from 2026-01-01 --to 2026-12-31 --compare tables/westkade-2026.csv --tolerance-minutes 4 --report out/westkade-2026.html --verbose
```

- 1,411 high and low waters compared, all within 4 minutes
- 2 charts redrawn by hand and looked at: 25 October and 26 October
- Not touched: the printed yearly booklet, which has its own table
