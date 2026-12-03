# TWSE Stock Price Tracker

輸入臺灣證券交易所的上市證券代號，例如 `2618`（長榮航）或 `0050`（元大台灣50）。選擇年份後，畫面會顯示每日收盤價、平均收盤價、最新收盤價及計入的交易日數。可滑過圖表查看單日價格，也可拖曳放大。

## 在 Mac 安裝與開啟

1. 解壓縮 ZIP，將 `TWSE-Stock-Tracker` 資料夾移到「文件」。
2. 使用 Python 3.11 或更新版本。可在終端機輸入 `python3 --version` 檢查，或至 [Python 官網](https://www.python.org/downloads/macos/) 安裝。
3. 開啟「終端機」，執行下列指令。若存到其他位置，請將第一行的路徑改為實際位置。

   ```bash
   cd ~/Documents/TWSE-Stock-Tracker
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   .venv/bin/python -m streamlit run app.py --server.address 127.0.0.1
   ```

4. 瀏覽器通常會自動開啟。也可以手動開啟 [http://127.0.0.1:8501](http://127.0.0.1:8501)。在終端機按 **Control + C** 可關閉程式。

下次開啟時，進入同一資料夾，再執行最後一行即可。請保留解壓縮後的整個資料夾。

## 行情與計算方式

- 使用台灣時間判斷年份。當年顯示從年初到最新已發布收盤價的交易日。過去年份可以查詢 2010 年起的全年資料。
- 每個有有效收盤價的交易日權重相同，金額以新台幣顯示至小數點後兩位。圖表、平均值與交易日數共用同一批價格。
- 以[臺灣證券交易所個股日成交資訊](https://www.twse.com.tw/zh/trading/historical/stock-day.html)的原始收盤價為主。若部分月份無法取得證交所行情，會盡可能以 Yahoo Finance 補足，並列出使用備援資料的日期。Yahoo 的歷史收盤價已反映分割，程式會先依已知分割比率還原，使用的資料來源也會顯示在畫面上。
- 備援仍缺資料時，應用程式會以[證交所市場成交資訊](https://www.twse.com.tw/zh/trading/historical/fmtqik.html)核對市場交易日，列出未取得收盤價的日期，並將平均價標示為部分資料。若市場日曆也無法讀取，會標示受影響的月份。
- 分割查詢使用 Yahoo Finance 公司行動資料，0050 的 2025 年分割以[證交所公告](https://www.twse.com.tw/staticFiles/news/news/tsecnews/8a8216d696b406fc0196ce290acb0065.pdf)為準。期間有分割時，另外以期末單位計算分割調整平均價。圖表仍顯示每日原始價格並標記分割日。
- 首次查詢需連網，資料快取約 15 分鐘。日資料發布時間依行情來源而定。若海外資料來源無法連線，證交所行情仍可獨立使用。
