# 小西灣天氣數據收集器（Siu Sai Wan Weather Collector）

從 **嶺南衡怡紀念中學（小西灣）自動氣象站**、**香港天文台（HKO）開放數據 API** 與 **Open-Meteo 數值天氣預報 API** 同步收集實時觀測與歷史預報快照，存入結構化 SQLite 資料庫與 CSV，直接對齊「外部模型預報 vs. 小西灣實測」以支援微氣候誤差修正與預報網站。

> 資料來源：
> - 嶺南衡怡紀念中學自動氣象站：<http://weather.lhymss.edu.hk/weather/Weather_Summary_LHYMSS.htm>
> - 香港天文台開放數據：<https://data.weather.gov.hk/>
> - Open-Meteo（座標 `22.2644, 114.2498`）：<https://open-meteo.com/>

## 資料表一覽（`data/weather.db`）

### 小西灣實測（LHYMSS）
- `observations_1min`：每 1 分鐘精度觀測（`downld08.txt` / `downld02.txt`），含溫度、露點、濕度、氣壓、風速／陣風／風向角度、雨量、降雨率、太陽輻射、UV 指數等 30+ 欄位。
- `live_snapshots`：每 5 分鐘 HTML 摘要（含 10 分鐘平均風速、當日累積雨量與極值時間）。
- `daily_summaries`：本月與上月每日氣候統計（`NOAAMO.TXT` / `NOAAPRMO.TXT`）。
- `monthly_summaries`：近兩年每月氣候統計（`NOAAYR.TXT` / `NOAAPRYR.TXT`）。

### 外部預報與區域參照（HKO + Open-Meteo）
- `open_meteo_forecasts`：以 `(issued_hour, target_time)` 為鍵的逐小時預報快照（記錄 `lead_hours`，保留過去不同發報時間的預報版本供日後訓練誤差修正模型）。
- `hko_regional_obs`：天文台分區實時觀測（包含鄰近的**筲箕灣、將軍澳、香港天文台、赤柱**氣溫與**東區**小時雨量）。
- `hko_current_status`：天文台現時天氣圖示代碼、生效天氣警告（`warnsum`）與熱帶氣旋資訊。
- `hko_local_forecasts`：本港地區天氣預報（`flw`）。
- `hko_nine_day_forecasts`：九天天氣預報（`fnd`，含北角海水溫度與顯著降雨概率 PSR）。
- `v_hourly_model_vs_actual`（SQL View）：自動把小西灣每分鐘實測聚合為逐小時數據，並與 Open-Meteo 模型數值對齊，直接計算 `temp_bias`、`hum_bias`、`pressure_bias`。

### 香港光污染與夜空光學環境（DATA.GOV.HK + 本校氣象站對齊）
- `hko_visibility_obs`：天文台最新十分鐘平均能見度（`LTMV`，含鄰近的**西灣河**、橫瀾島、中環、赤鱲角）。
- `epd_aqhi_obs`：環保署全港 18 個一般及路邊監測站每小時空氣質素健康指數（AQHI，含**東區**）。
- `epd_pollutant_obs`：環保署過去 24 小時全港 18 站每小時污染物實測（`PM2.5`、`PM10`、`NO2`、`O3`、`SO2`、`CO`），供東區 PM2.5 嚴格因果回測。
- `air_quality_hourly` / `air_quality_forecast_snapshots`：Open-Meteo 小西灣座標逐小時 `PM2.5`、`PM10` 與氣溶膠光學厚度（`AOD`）及多發報時間快照（`lead_hours`）。
- `hko_sky_camera_obs`：香港天文台 4 個實時天氣鏡頭（清水灣、太平山、橫瀾島、中環碼頭）上方純天空像素光度、R/B 色溫比與 23:00 約章熄燈追蹤（僅存數值、不存圖片）。
- `hko_optical_obs`：天文台夜間草溫（17:00–08:00 輻射冷卻雲量代理）及太陽直接／漫射輻射比例。
- `hko_astronomy_daily`：天文台每日日出日落（`SRS`）及月出月落（`MRS`）時刻。
- `hk_light_inventory`：每週自動彙總路政署全港約 14.5 萬支公共街燈空間網格、18 區密度與本校半徑 500m / 1km / 2km 統計，以及數字政策辦公室多功能智慧燈柱摘要。
- `v_hourly_night_environment`（SQL View）：逐小時對齊本校氣象站實測濕度／風速／雨量、雲量、西灣河能見度、東區 AQHI／PM2.5、天文台天空光度與草溫漫射指標，支援「夜空與光害環境」互動分頁與微氣候光害因果回測。

## 使用方式

```bash
# 1. 首次完整回填（小西灣 8 日 1 分鐘 + NOAA + Open-Meteo 過去 8 日與未來 3 日 + 天文台）
python3 -m collector.main --mode backfill --export-csv --stats

# 2. 日常增量更新（小西灣近 48h + 天文台 + Open-Meteo 未來 3 日預報快照）
python3 -m collector.main --mode poll --export-csv --stats

# 3. 僅補抓外部 API（例如加 --past-days 8 補回過去 8 天 Open-Meteo 對照）
python3 -m collector.main --mode external-only --past-days 8 --export-csv --stats

# 4. 本機背景持續收集（小西灣每 5 分鐘、天文台每 15 分鐘、Open-Meteo 與九天預報每 60 分鐘）
python3 -m collector.main --mode daemon --interval 300

# 5. 查看所有資料表統計與小西灣 vs. Open-Meteo 偏差
python3 -m collector.main --stats
```

## 免費自動化定時執行

### 方案 A：`crontab`
```cron
*/15 * * * * cd /path/to/siusaiwan-weather && /usr/bin/python3 -m collector.main --mode poll >> data/cron.log 2>&1
```

### 方案 B：GitHub Actions（免費 24/7）
專案已附帶 `.github/workflows/collect.yml`，推送至 GitHub 後即會每 15 分鐘自動執行 `--mode poll --export-csv` 並保存最新資料。
