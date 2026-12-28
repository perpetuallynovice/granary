"""The visuals system: charts that know nothing about each other.

Read the files in this order:

1. `visual.py`: what a visual is, and what one place on a page remembers.
2. `catalog.py`: the list of every visual that exists.
3. `reading.py`: reading a visual's data, and keeping it until something changes.
4. `frame.py`: the title, the menus and the outline that all visuals share.
5. `page.py`: a page made from a list of visuals, and the callbacks for all of them.

Every other file here is one visual. `docs/ADDING_A_VISUAL.md` shows how to add one.
"""
