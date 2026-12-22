# Delvefall

Magic: The Gathering has over 30,000 different cards, and many of them do nearly the same thing in different words. Type in the name of a card you like and Delvefall shows you the others that do what it does, so you can find a cheaper version, a spare, or one your friends have never seen. It is free, with no account and no adverts.

**[delvefall.com](https://delvefall.com)**

![Search results for the card Merfolk Looter: the card and its rules text at the top, and below it a row of cards that do the same thing, each with a match percentage and a price](.github/images/search.jpg)

## Features

- **[Card search](https://delvefall.com/search?q=Merfolk+Looter):** type a card's name and get similar cards, closest first, each showing the line of text that matched and its price. Click one ability on the card to search for that ability alone, or filter by colour, price and more.
- **[Unique cards](https://delvefall.com/unique):** the same idea turned around. It deals you cards that nothing else in the game resembles, and lists the top 100.
- **[Custom card](https://delvefall.com/custom):** designed your own card? Type what it does and see which printed cards already do something like it.
- **[Deck lens](https://delvefall.com/deck):** paste a Commander deck or import it from Moxfield or Archidekt. It shows how original, expensive, popular, old and annoying to play against the deck is, then helps you swap cards one at a time.
- **[Precons](https://delvefall.com/precons):** the official ready-made Commander decks, ranked in the same five ways.

New cards and prices arrive by themselves every day.

## Findings

**Ready-made language models misread Magic cards.** "Draw a card, then discard a card" is a benefit, while "Discard a card: Draw a card" makes you pay first. The words are the same, so the model the site launched with called them 98% similar. I put together 26 hand-checked test questions out of traps like that and tried five models from Hugging Face. The best got 21 right, and all five failed some of the same questions.

**Training a model on Magic fixed most of it.** I took the strongest small one, Google's EmbeddingGemma, and trained it on thousands of examples built from real card text, including pairs where one word flips the meaning. It got 25 of the 26, and the test questions were kept out of its training.

**The missing training data already existed, made by volunteers.** The next step was teaching the model what an ability is about, which needs examples labelled by people, and I had none. Scryfall Tagger is a community project where volunteers tag cards by what they do, but a tag belongs to a whole card, not to one of its abilities. The way round it was the 11,680 cards with only one line of text, where every tag has to be about that line. After training on those, the share of a line's real tags that the model ranked in its top ten went from 47% to 78%.

**Two opinions beat one.** Each match is scored once on the card's text and once on its tags, then averaged. An even split did better in testing than leaning towards either side.

**Original does not mean unpopular.** Across the ready-made Commander decks, how original a deck is has almost no connection to how much its cards get played.

The full story of the model, with every test and score, is in [training/README.md](training/README.md). The reasons behind the rest of the site are in [docs/how-it-works.md](docs/how-it-works.md).

## Tech stack

- **Python and Flask** run the website
- **PostgreSQL with pgvector** stores the cards and finds the closest matches
- **EmbeddingGemma**, fine-tuned with sentence-transformers, turns card text into numbers that can be compared
- **Jinja templates and plain JavaScript** make up the pages
- **Railway** hosts the site, the database and the daily update
- **GitHub Actions** runs the tests on every push

## What I learnt

**People wanted cards that work the same, not cards worded the same.** I set out to build something that understood how Magic cards are written. When friends tried it, matching on wording mostly frustrated them. Changing direction was hard, and finding labelled data was harder than I expected. Tagger was the breakthrough, because its tags link cards that do the same job in different words.

**More data brings its own problems.** Some tags describe things the text never mentions, such as what a card costs to play, so I had to work out which ones were worth learning from.

**Test the server settings at the start.** I would try different numbers of workers and threads before launch, not after. Memory is most of what the site costs to run, and I paid for more than it needed before I measured it.

**The hardest part is deciding what a good result is.** Llanowar Elves and Rampant Growth both give you more mana to spend. One is a creature that makes it every turn, the other is a spell that fetches a land. I decided they are not similar, but a player could fairly disagree. Every reported card and every tag needs the same kind of judgement.

## Credits

- Card data, prices and images come from [Scryfall](https://scryfall.com), and the tags from the volunteers of [Scryfall Tagger](https://tagger.scryfall.com)
- Play rates and salt scores come from [EDHREC](https://edhrec.com), and the ready-made deck lists from [MTGJSON](https://mtgjson.com)
- The model is a fine-tune of Google's EmbeddingGemma, provided under the [Gemma Terms of Use](https://ai.google.dev/gemma/terms)

Delvefall is unofficial Fan Content, not approved or endorsed by Wizards of the Coast.
