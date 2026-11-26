---
description: Question/answer flashcards for active recall across the whole lecture.
strategy: whole
template: notes
effort: medium
---
Write **flashcards** for the whole lecture.
- Group cards by topic with `\section*{<topic>}`.
- Each card is a two-column row of a `longtable` with `p{0.42\linewidth}` and `p{0.5\linewidth}` columns: question on the left, answer on the right, `\midrule` between cards. Start each table with `\begin{longtable}{p{0.42\linewidth}p{0.5\linewidth}}` and `\toprule \textbf{Question} & \textbf{Answer} \\ \midrule \endhead`.
- Cover every definition, classification, equation and the lecturer's key examples. Typically 40–80 cards.
- Questions should test understanding, not just recall of wording.
