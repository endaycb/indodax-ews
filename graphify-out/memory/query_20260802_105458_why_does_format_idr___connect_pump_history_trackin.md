---
type: "query"
date: "2026-08-02T10:54:58.376877+00:00"
question: "Why does format_idr() connect Pump History Tracking to 7 other communities?"
contributor: "graphify"
outcome: "useful"
source_nodes: ["format_idr()", "get_logger()", "Engine", "Scanner", "utils.py"]
---

# Q: Why does format_idr() connect Pump History Tracking to 7 other communities?

## Answer

Jawaban: status 'bridge' format_idr() adalah ARTEFAK pengukuran, bukan bridge arsitektural. Bukti dari graph: degree 34, menyentuh 8 community, TAPI 0 edge keluar - format_idr adalah pure sink (24 calls + 8 imports, semuanya masuk; utils.py L204). Betweenness centrality memperlakukan sink yang dipanggil semua orang sama dengan koordinator sungguhan, padahal tidak ada informasi yang MENGALIR lewatnya: ia terminal. Bandingkan dengan Engine (deg 31, 5 community, 28 dari 31 edge bertipe 'method' = miliknya sendiri) dan Scanner (deg 27, 4 community, 16 'method') - degree keduanya digelembungkan oleh method milik sendiri, tapi bridging mereka nyata karena Engine memegang cadence scan dan membaca settings live. get_logger() malah menyentuh 10 community dengan degree cuma 18, pola sink yang sama. Community 'Pump History Tracking' untuk format_idr juga artefak: ia tinggal di utils.py, Louvain menaruhnya di cluster yang tarikannya paling besar (13 dari 34 tetangga). Ini kelas false positive yang sama yang sudah dicatat CLAUDE.md soal 'surprising connections' hasil co-location. Betweenness sebenarnya didominasi node-file: scanner.py 0.2289, utils.py 0.1678, webapp.py 0.1639, config.py 0.1331 - semuanya di atas format_idr (0.082). Expanded from original query via vocab: query dijawab lewat 'graphify explain format_idr' + perbandingan degree/relation/community terhadap get_logger, Engine, Scanner.

## Outcome

- Signal: useful

## Source Nodes

- format_idr()
- get_logger()
- Engine
- Scanner
- utils.py