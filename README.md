# fointac-media
This is the very beginning of my coding experience.

## Kalshi connection

`kalshi_client.py` connects to the Kalshi Trade API. Install the libraries with
`pip install requests cryptography`, then run `python kalshi_client.py markets`.
For your own balance and positions, create an API key in Kalshi and set
`KALSHI_API_KEY_ID` and `KALSHI_PRIVATE_KEY_PATH` (instructions at the top of the file).
Never commit your `.pem` key file.
