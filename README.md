# 全球涨幅榜

美股、加密货币、日本、A股、港股、韩国、台湾 7 个市场，30 / 90 / 120 / 180 天涨幅前十。
每小时由 GitHub Actions 自动重新计算（`build.py`），结果发布到 GitHub Pages。

数据来源：TradingView 选股器、Yahoo Finance、Binance、东方财富 F10、CoinGecko，外文简介经谷歌翻译。仅供参考，不构成投资建议。

本地运行：`python3 gainers.py`（打开 http://127.0.0.1:8765 ，需要把 `site/index.html` 换成本地版）。
