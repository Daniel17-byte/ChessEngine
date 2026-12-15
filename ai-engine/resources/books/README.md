# Rodent IV opening book

[rodent.bin](https://github.com/nescitus/rodent-iv/blob/5760f4752a84172ffc20fa28f542bdf86f77dcec/books/rodent.bin) is the original Polyglot data from the Rodent IV repository. This copy lets the web service and CLI use the book without a separate Rodent engine checkout.

SHA-256 `4a65869ba4081398bfa0804b953502352815dcfae49ad5af9726a69d46047786`

Use `--opening auto --book-moves 8` for weighted play through Black's eighth move. Use `--opening off` to skip the book. Preferred lines apply only while the moves match. A position missing from the book returns control to the selected engine strategy.
