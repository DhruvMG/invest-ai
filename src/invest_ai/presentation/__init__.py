"""What the report and the Streamlit app show, built from stored data.

`view` loads a company's stored data and valuation; `research` turns research
outputs into cited items; `markdown` and `charts` render them. The report and the
app share these, so both always show the same thing.
"""

DISCLAIMER = "For educational purposes only. Not investment advice."
DATA_SOURCES = (
    "SEC EDGAR (filings and XBRL financials), Yahoo Finance or Tiingo (prices), FRED (DGS10)"
)
