---
type: "query"
date: "2026-08-02T10:57:44.144332+00:00"
question: "Should the Runtime Settings & Dashboard API community (cohesion 0.066, 70 nodes) be split?"
contributor: "graphify"
outcome: "useful"
source_nodes: ["get()", "module_enabled()", "update()", "settings_store.py", "webapp.py"]
---

# Q: Should the Runtime Settings & Dashboard API community (cohesion 0.066, 70 nodes) be split?

## Answer

TIDAK - cohesion rendah di sini artefak metrik, bukan smell. Bukti: (1) ARAH - 42 edge settings_store<->webapp SEMUANYA webapp->settings_store, NOL edge balik. Itu dependensi berlapis yang bersih, bukan coupling kusut; Louvain bekerja di graph undirected jadi buta terhadap pembedaan ini - blind spot yang sama yang memproduksi false positive format_idr. (2) TOPOLOGI - 29 dari 42 edge (69%) menuju hanya dua fungsi: get() 21x dan module_enabled() 8x. Itu bintang, bukan mesh. Topologi bintang punya cohesion rendah SECARA KONSTRUKSI karena daunnya (18 route API) tidak saling terhubung - dan memang tidak seharusnya. Cohesion 0.066 sedang mengukur 'route tidak saling memanggil', yang justru yang diinginkan dari HTTP handler. (3) NOISE - 2 node ber-source_file kosong (Any dari typing, post dari dekorator Flask) menyumbang 14 edge palsu ke C0, menggelembungkannya; sekeluarga dengan orphan C18. (4) CEK DRIFT NYATA - 30 key dibaca lewat get(), semua ada di _DEFAULTS (34 key); 4 sisanya (modules, mutes, presets, price_alerts) punya accessor bertipe sendiri: get_modules/is_muted/list_presets/get_price_alerts. Tidak ada orphan read. TEMUAN NYATA SATU-SATUNYA: asimetri baca/tulis. update() settings_store.py:144 adalah allowlist ketat yang memvalidasi dan meng-clamp tiap field satu per satu, tapi get() settings_store.py:139 cuma _data.get(key, default) tanpa penjagaan. Tulis dijaga, baca tidak. Hari ini tidak ada drift, tapi rename di _DEFAULTS akan rusak senyap di sisi baca - default call-site diam-diam jadi nilainya dan semuanya tampak jalan.

## Outcome

- Signal: useful

## Source Nodes

- get()
- module_enabled()
- update()
- settings_store.py
- webapp.py