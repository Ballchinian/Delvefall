# How the model works

Delvefall compares cards one line of rules text at a time. A language model turns each line into 768 numbers, placed so that lines with similar meanings end up close together. A second score compares what the cards are tagged as doing. The two are averaged into the percentage on the site.

The starting model is Google's EmbeddingGemma, and the sentence-transformers library does the training. Everything below was built for this project: the training data, the tests, and the steps that turn numbers into a match.

## Why a ready-made model was not enough

"Draw a card, then discard a card" and "Discard a card: Draw a card" use the same words and mean different things. The model the site launched with called them 98% similar. Five ready-made models were tried on 26 hand-written questions like that one, and the best got 21 right. All five confused tapping a card with untapping it.

## What it was taught

**First, when two lines mean the same thing.** Thousands of examples were made from real card text:

- lines that differ only in a number or a small detail count as the same
- lines with one word flipped, such as tap to untap or gain to lose, count as different
- old and new wordings of the same effect count as the same
- lines that share an opening, such as "At the beginning of your upkeep", but do different things count as different

That version got 25 of the 26 questions right. None of them were in its training.

**Then, what a line is about.** Volunteers at Scryfall Tagger tag whole cards, not single lines. On a card with only one line, though, every tag has to describe that line, so those cards became the examples. Harder examples pair the right tag with a closely related wrong one. Tags that cannot be worked out from the text, such as ones about a card's cost, were left out. The share of a line's real tags that the model ranked in its top ten rose from 47% to 78%. This is the version the site uses.

## From numbers to a match

1. **Clean the line.** The card's own name becomes "this card", and most reminder text in brackets is dropped, so neither affects the match.
2. **Find the closest lines** on other cards.
3. **Quieten common lines.** Thousands of cards have flying, so sharing it says little. A line on five cards or fewer keeps its full weight.
4. **Turn closeness into a percentage.** Raw scores bunch together, so a scale fitted to hand-judged pairs spreads them out. The scale only suits the model it was made for.
5. **Compare the tags.** Rare tags count for more than common ones. Each tag also brings its broader parent tags, at half weight.
6. **Average the two scores**, half each. If the searched line has no tags, the text score is used alone.

## Which line a tag belongs to

To let someone search by one ability, the site has to guess which line of a card each tag describes. It looks at the 200 most similar lines on other cards. If they carry the tag far more often than cards in general do, the line gets it. A second pass repeats this using the first pass's answers. A tag that fits no line is given to none.

On nine cards labelled by hand, 88% of the tags it placed were right, and it found 84% of the ones it should have.

## Tags for a card someone types in

A made-up card has no tags, so the custom card page suggests some. Two guesses are combined: a small model trained to predict tags from a line's numbers, and the tags on the ten most similar lines. The suggestions belong to one version of the main model and are not used with any other.

## The files in `exams/`

These hold the test questions and the judgements made by hand. The scripts read them as data, and nothing can rebuild them.
