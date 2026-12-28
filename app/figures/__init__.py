"""Functions that turn a table of numbers into a chart.

A figure function takes a pandas table and returns a Plotly figure. It never
opens the database and never contains a callback, so it can be tested with a
small hand-made table. A page callback fetches the data and places the result.
"""
