**The chart is right, the label under it is wrong.** The tide times are stored in UTC, and the axis adds one hour for the harbour's time zone. After the clock change that hour should be gone, but the offset is read once when the server starts and then kept.

So every chart drawn since 25 October is labelled one hour late. A restart hides it until the next clock change.

Two ways to fix it:

1. **Per chart:** look the offset up for the day the chart shows. Also right for old charts.
2. **At midnight:** refresh the stored offset once a day. Smaller, but a chart of last July stays wrong.

I would do the first. Which one do you want?
