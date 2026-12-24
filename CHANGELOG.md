# Changelog

## [1.3.1](https://github.com/Shelfrip/ShelfRip/compare/v1.3.0...v1.3.1) (2026-12-24)


### Bug Fixes

* keep open sections and scroll position when screens refresh ([#116](https://github.com/Shelfrip/ShelfRip/issues/116)) ([780c9d2](https://github.com/Shelfrip/ShelfRip/commit/780c9d24b6ebf761e242f1a2cedc9824e23553a8))

## [1.3.0](https://github.com/Shelfrip/ShelfRip/compare/v1.2.0...v1.3.0) (2026-12-20)


### Features

* add audio and subtitle retention preferences ([#83](https://github.com/Shelfrip/ShelfRip/issues/83)) ([a6e2e86](https://github.com/Shelfrip/ShelfRip/commit/a6e2e861385439fa50356aa7db04bca9e318cf52))
* add brrr push notifications ([#63](https://github.com/Shelfrip/ShelfRip/issues/63)) ([bd0c3ed](https://github.com/Shelfrip/ShelfRip/commit/bd0c3ede8bb2f67d0aa67eb084fc82a5188c1c5f))
* add optional AniDB identification in review ([#92](https://github.com/Shelfrip/ShelfRip/issues/92)) ([0288ade](https://github.com/Shelfrip/ShelfRip/commit/0288ade86508a03aeca9b6e5475086730af03e4c))
* add provider search priorities and remembered choices ([#95](https://github.com/Shelfrip/ShelfRip/issues/95)) ([1e1dc5d](https://github.com/Shelfrip/ShelfRip/commit/1e1dc5d8e8f851316c77d63a66558861f01a331c))
* add TheTVDB matching and episode orders ([#94](https://github.com/Shelfrip/ShelfRip/issues/94)) ([7cdafff](https://github.com/Shelfrip/ShelfRip/commit/7cdafffba10762222a97de97a8fe98f2bfaa2547))
* add TV artwork, metadata, themes, and subtitles ([#69](https://github.com/Shelfrip/ShelfRip/issues/69)) ([2806d76](https://github.com/Shelfrip/ShelfRip/commit/2806d76e6e06112e24fbcb9948591697137d2be0))
* allow provider IDs to be omitted from generated names ([#80](https://github.com/Shelfrip/ShelfRip/issues/80)) ([afcf62a](https://github.com/Shelfrip/ShelfRip/commit/afcf62a126d6ba26d22a3717ea756a7b90411fad))
* browse existing movies shows and music in the library ([#84](https://github.com/Shelfrip/ShelfRip/issues/84)) ([6f8b8a0](https://github.com/Shelfrip/ShelfRip/commit/6f8b8a0e5fdb6eb1e576be9cf33d41195bf554e0))
* link the Shelfrip Discord from the app, README and site ([#97](https://github.com/Shelfrip/ShelfRip/issues/97)) ([2d612c4](https://github.com/Shelfrip/ShelfRip/commit/2d612c40266014b19e60c802fea7bd7618a3ef64))
* **macos:** add experimental drive and desktop integration ([#36](https://github.com/Shelfrip/ShelfRip/issues/36)) ([bde3dce](https://github.com/Shelfrip/ShelfRip/commit/bde3dceb176387ef11b66f00a4cf62d82dc4bca2))
* share provider choices across disc labels ([#96](https://github.com/Shelfrip/ShelfRip/issues/96)) ([8f55908](https://github.com/Shelfrip/ShelfRip/commit/8f559089c9757099384ce6a18238014a31abd8f3))
* show and correct disc numbers in review ([#93](https://github.com/Shelfrip/ShelfRip/issues/93)) ([85e520a](https://github.com/Shelfrip/ShelfRip/commit/85e520a409f06612902ff5de46877ae1aee6fc84))


### Bug Fixes

* **filing:** fall back to copying across mount boundaries ([#107](https://github.com/Shelfrip/ShelfRip/issues/107)) ([ab90717](https://github.com/Shelfrip/ShelfRip/commit/ab90717a8f74eb84fbb03d124067c5a27fba672c))
* make disc details and review rows responsive ([#73](https://github.com/Shelfrip/ShelfRip/issues/73)) ([5a3073b](https://github.com/Shelfrip/ShelfRip/commit/5a3073b528268d843cd050a6850edaf3fae0810c))
* **naming:** derive episode blocks from disc number and count ([#109](https://github.com/Shelfrip/ShelfRip/issues/109)) ([60a5d5f](https://github.com/Shelfrip/ShelfRip/commit/60a5d5f63c3a677965ec5df9f11d0027c9172f14))
* reconsider movie guesses after episode-shaped disc scans ([#78](https://github.com/Shelfrip/ShelfRip/issues/78)) ([5d9b41f](https://github.com/Shelfrip/ShelfRip/commit/5d9b41f0f25046ca0598838308231d4c26b0f679))
* reflect the saved sharing preference in the library banner ([#70](https://github.com/Shelfrip/ShelfRip/issues/70)) ([663bd5a](https://github.com/Shelfrip/ShelfRip/commit/663bd5a48bd7aa9c639cc20ecb79f3fc1a8b704d))
* refresh drive state promptly after ejecting ([#76](https://github.com/Shelfrip/ShelfRip/issues/76)) ([80190a2](https://github.com/Shelfrip/ShelfRip/commit/80190a2102464c8f404fcd84fb17045849f49917))
* report entirely missing TV seasons using local metadata ([#88](https://github.com/Shelfrip/ShelfRip/issues/88)) ([cf53494](https://github.com/Shelfrip/ShelfRip/commit/cf534943140c20b0e0b1c9bcaff2456195130696))
* respect provider identities when matching library media ([#91](https://github.com/Shelfrip/ShelfRip/issues/91)) ([6b62721](https://github.com/Shelfrip/ShelfRip/commit/6b627219e924d380d829b3d83100123d8ddce7bd))
* show correction guidance until disc review is available ([#72](https://github.com/Shelfrip/ShelfRip/issues/72)) ([473fabd](https://github.com/Shelfrip/ShelfRip/commit/473fabde10fa9ce32058a9d0a36abe48badb2a20))
* show per-drive results when starting a rip ([#74](https://github.com/Shelfrip/ShelfRip/issues/74)) ([cbd76c6](https://github.com/Shelfrip/ShelfRip/commit/cbd76c6520d03034a07036e6ab4d94ac41050866))
* tailor library report checks to the selected media server ([#71](https://github.com/Shelfrip/ShelfRip/issues/71)) ([9426f6d](https://github.com/Shelfrip/ShelfRip/commit/9426f6dbf89d63d2a14b8b61b8272e5b96f77604))
* **web:** make the Done button dismiss damaged discs ([#114](https://github.com/Shelfrip/ShelfRip/issues/114)) ([a9858c1](https://github.com/Shelfrip/ShelfRip/commit/a9858c11a9a41ebab9576decfd8f7c918d238a29))
