alias c := check
alias css := lint-css
alias p := preview

lint-css:
    ./scripts/lint-css.sh

preview:
    quarto preview _quarto

check *args:
    ./scripts/check.py {{args}}
