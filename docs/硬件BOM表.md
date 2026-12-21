# Plan B 硬件采购 BOM（RK3568 K1 Mini 4+32GB）
更新日期：2026-12-05｜币种：人民币
> 商品详情页与搜索入口分开标识；未获取到的淘宝SKU直链及真实购买截图不伪造。图片列中已有图为商品主图，并非购买界面截图。预算为采购规划，不代表实时成交价。
## 一、基础硬件
| 编号 | 品牌型号与规格 | 数量 | 整项预算（元） | 采购验收与适配要求 | 采购链接 | 购买界面图片 |
|---|---|---:|---:|---|---|---|
| HW01 | KICKPI K1 Mini，RK3568B2；4GB DDR、32GB eMMC；四核 Cortex-A55 2GHz、Mali-G52、1 TOPS NPU；141×80mm；12V DC；双千兆网口、USB-A 2.0/3.0 各1、Type-C OTG | 1套 | 497.94 | 购买12v电源的配套，显示器我自己有 | [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=KICKPI%20K1%20Mini%20RK3568%204GB%2032GB) / [官方规格]([K1 MiNi 瑞芯微RK3568开发板安卓ARM嵌入式主板linux物联网核心板-淘宝网](https://item.taobao.com/item.htm?abbucket=0&id=747837446367&mi_id=00006LaW3ozSZsF5fkya9wV1Ll0iBqEiPU5oB2jI-w24KJc&ns=1&skuId=6081404256631&spm=a21xtw.29178619.product_shelf.12.b31bbe88ofBFMy&xxc=taobaoSearch)) | ![](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205110303621.png) |
| HW02 | **DFRobot DFR0231-H**，PN532，UART/I²C 切换款，首轮使用 UART | 1 块 | 159.00 | 成套的就可以，DF作为成熟的电子原件商，这套设备能够完成我的多种创意。 | [商品详情页](https://www.dfrobot.com.cn/goods-2029.html) / [备用入口](https://linpro.dfrobot.com.cn/goods-2029.html) | ![image-20261205110429740](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205110429740.png) |
| HW03 | 微雪 CP2102 USB UART Board Type C，20644；3.3V TTL串口 | 1块 | 27.27 | RFID串口；TX/RX交叉，共地，烧录用和通信会用的串口模块 | [商品详情页](https://www.waveshare.net/shop/CP2102-USB-UART-Board-Type-C.htm) | ![image-20261205110534838](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205110534838.png) |
| HW04 | 微雪 USB TO AUDIO，18833；USB声卡、双麦克风和功放一体 | 1块 | 43.43 | 不带大喇叭套餐；验证 Linux ALSA录放音 | [商品详情页](https://www.waveshare.net/shop/USB-TO-AUDIO.htm) | ![](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205110620379.png) |
| HW05 | **麦克风已集成在 HW04**，不再购买桌面麦克风 | 不单购 | 0.00 | 合并项，保留编号便于对照旧清单 | 见 HW04 | 不单购 |
| HW06 | 微雪 8Ω 2W Speaker (B)，27859；20×30×6.8mm；PH1.25 2P | 1只 | 9.09 | 单只；商城参考9.09元，预算含余量；核对差分输出,声音输出核心件 | [商品详情页](https://shop.aerpu.com/product/8ohm-2w-speaker-b/) | ![](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205110709444.png) |
| HW07 | **功放已集成在 HW04**，不再购买 PAM8406 | 不单购 | 0.00 | 合并项 | 见 HW04 | 不单购 |
| HW08 | USB-A公对母延长线0.2–0.5m；PH2.0 4P至PH1.25 2P定制线 | 各1 | 3.9+2.4 | 延长线支持数据；扬声器线按音频模块实际单通道差分针脚配，勿将负端接地 | [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=USB%20A%20%E5%85%AC%E5%AF%B9%E6%AF%8D%20%E6%95%B0%E6%8D%AE%E5%BB%B6%E9%95%BF%E7%BA%BF%200.3%E7%B1%B3) / [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=PH2.0%204P%20PH1.25%202P%20%E5%AE%9A%E5%88%B6%E7%BA%BF) | ![image-20261205110852735](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205110852735.png)<br />![image-20261205111339712](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205111339712.png) |
| HW09 | SanDisk SDSQUNC-032G-ZN3MN，32GB microSDHC | 1张 | 94.90 | 条件项：主板已有32GB eMMc，这个主要用来做备份镜像 | [商品详情页](https://item.jd.com/product/wZ6zsSBa1ZB_4_3forkXvw.html) | ![image-20261205111420626](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205111420626.png) |
| HW10 | K1 Mini 原厂 DC 12V 电源适配器及电源线 | 1套 | 0.00 | 直接走官方套餐 | [随主板向官方淘宝店配购](https://ozfc68l6j343ysxcgk2ddg9spdv7d8o.taobao.com/) | 随官方套餐 |
| HW11 | **独立功放电源取消**，HW04 由主板 USB 供电 | 不单购 | 0.00 | 主板 USB 总供电能力待实测，不足时另评估供电式 USB Hub 及空间 | 见 HW04/HW10 | 不单购 |
| HW12 | USB-A 转 USB-C 数据线，DFRobot FIT0641（或等效） | 1根 | 15.00 | 连接PC与主板 Type-C OTG烧录；不是供电口；参考15元 | [商品详情页](https://www.dfrobot.com.cn/goods-2977.html) | ![image-20261205111531963](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205111531963.png) |
| HW13 | USB-A 转 USB-C 数据线，DFRobot FIT0641 | 1根 | 15.00 | 主板Host连接CP2102；套件送线时扣除 | [商品详情页](https://www.dfrobot.com.cn/goods-2977.html) | ![image-20261205111550168](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205111550168.png) |
| HW14 | **绿联 20160，CAT6 成品网线，2 米** | 1 根 | 4.90 | 前次京东网页参考；复用现有网线也可 | [京东商品详情页]([绿联六类网线 千兆高速宽带网络线 CAT6类家用电脑笔记本路由器双接头成品跳线兼容2.5g黑色0.5米20158[行情 报价 价格 评测]-京东](https://item.jd.com/1603934.html?pcdk=8MLVeOitLo3mHOz0sgwNsnEknb4gzaz_k_SkGYSk8rk%3D.M8AW.sbc1)) | ![image-20261205111637594](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205111637594.png) |
| HW15 | NTAG213 NFC白色不干胶标签，13.56MHz，直径25–30mm | 10片 | 6.9 | 固定UID；不要买成S50或UID可改写卡；普通非抗金属型 | [淘宝精准搜索（非商品直链）]([NFC芯片贴纸音乐墙手机快捷指令一碰传NTAG213/215标签防伪溯源-tmall.com天猫](https://detail.tmall.com/item.htm?abbucket=9&id=696768762406&mi_id=0000XYr7RVtRz30jrVw6x4d3Dd9Ude9yqo-mHSqFhp5jXDQ&ns=1&priceTId=2147847017964406312194118e21bd&skuId=4942412129351&spm=a21n57.1.hoverItem.4&utparam={"aplus_abtest"%3A"ad7ec857b2d796f720b0251b5300fe43"}&xxc=taobaoSearch)) | ![image-20261205111809221](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205111809221.png) |
| HW16 | 12mm 常开瞬时无源按钮，非自锁，2脚或独立触点 | 5只 | 5.36 | 前段、后段、提问、监听、结束；按GPIO电平与上拉设计 | [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=12mm%20%E5%B8%B8%E5%BC%80%20%E7%9E%AC%E6%97%B6%20%E8%87%AA%E5%A4%8D%E4%BD%8D%20%E6%8C%89%E9%92%AE%20%E6%97%A0%E7%81%AF) | ![image-20261205112047877](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205112047877.png) |
| HW17 | **2.54mm 杜邦线三种接头组合，20cm，公公/公母/母母各一排** | 1 套 | 9.8 | 预算预留；PH2.0/PH1.25 接口另用对应转接线 | [京东商品候选](https://ic-item.jd.com/10096925776105.html) | ![image-20261205112111065](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205112111065.png) |
| HW18 | DFRobot 原型开发洞洞板；2.54mm孔距，尺寸按实物确认 | 1–2片 | 9.00 | 预算占位；若要求双面7×9cm则用淘宝备选 | [商品详情页](https://www.dfrobot.com.cn/goods-421.html) / [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=%E5%8F%8C%E9%9D%A2%20%E9%95%80%E9%94%A1%20%E6%B4%9E%E6%B4%9E%E6%9D%BF%207x9cm%202.54mm) | ![image-20261205112127510](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205112127510.png) |
| HW19 | 尼龙隔离柱、螺丝、螺母组合；M2.5/M3待确认 | 1包 | 6.62 | 按K1 Mini机械图与各模块孔径选配 | [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=M2.5%20M3%20%E5%B0%BC%E9%BE%99%20%E9%9A%94%E7%A6%BB%E6%9F%B1%20%E8%9E%BA%E4%B8%9D%20%E8%9E%BA%E6%AF%8D%20%E5%A5%97%E8%A3%85) | ![image-20261205112154261](C:\Users\geqingyu\AppData\Roaming\Typora\typora-user-images\image-20261205112154261.png) |
| HW20 | RK3568 芯片铝散热片、导热背胶；优先原厂配件 | 1套 | 10.00 | 可选项 | [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=RK3568%20K1%20mini%20%E6%95%A3%E7%83%AD%E7%89%87%20%E5%AF%BC%E7%83%AD%E8%83%8C%E8%83%B6) |  |

基础预算合计：**1000.80 元**（含可省TF卡94.90元及原厂电源40元；主板价格暂占位）。不单购TF卡时为 905.90 元。
## 二、可选动态表情模块
ESP32-S3 独立显示表情，RK3568通过UART发送状态。K1 Mini只有两个USB Host，基础方案已经分别使用RFID串口和USB音频；若继续使用独立USB-UART连接屏幕，必须增加Hub，或在确认3.3V电平、引脚复用和Linux设备配置后改用板载UART。Type-C OTG不默认当作第三个Host。
| 编号 | 品牌型号与规格 | 数量 | 整项预算（元） | 采购验收与配套要求 | 采购链接 | 购买界面图片 |
|---|---|---:|---:|---|---|---|
| OPT-F01 | 微雪 ESP32-S3-Touch-LCD-2.8，27690，V2触控版；240×320 IPS、16MB Flash、8MB PSRAM | 1块 | 180.00 | 不要购买2.8C圆屏或2.8B；按V2触控芯片CST3530使用对应固件 | [商品详情页](https://www.waveshare.net/shop/ESP32-S3-Touch-LCD-2.8.htm) | 待补真实购买页截图 |
| OPT-F02 | 微雪 CP2102 USB UART Board Type C，20644 | 1块 | 30.00 | 独立表情串口，不与RFID共用同一对TX/RX | [商品详情页](https://www.waveshare.net/shop/CP2102-USB-UART-Board-Type-C.htm) | 待补真实购买页截图 |
| OPT-F03 | DFRobot FIT0641 USB-A转USB-C数据线 | 1根 | 15.00 | Host或Hub连接OPT-F02，已有线可省 | [商品详情页](https://www.dfrobot.com.cn/goods-2977.html) | 待补真实购买页截图 |
| OPT-F04 | DFRobot FIT0641 USB-A转USB-C数据线 | 1根 | 15.00 | 屏幕独立供电/电脑烧录共用 | [商品详情页](https://www.dfrobot.com.cn/goods-2977.html) | 待补真实购买页截图 |
| OPT-F05 | DFRobot 5V/2.5A USB电源适配器，国标插头需确认 | 1个 | 15.00 | 仅给ESP32屏供电，不能给12V主板供电 | [商品详情页](https://mall.dfrobot.com.cn/goods-1612.html) | 待补真实购买页截图 |
| OPT-F06 | 屏幕V2原厂UART 4P尾线和转接线 | 1套 | 10.00 | 核对插距、线序、电平，仅接TX/RX/GND；不并联电源 | [屏幕商品页配线咨询](https://www.waveshare.net/shop/ESP32-S3-Touch-LCD-2.8.htm) | 待补真实购买页截图 |
| OPT-F07 | **【可选】M2 尼龙隔离柱、短螺丝及螺母**，按实际板厚/支架确认长度 | 1 套 | 10.00 | 套件内需配或与 HW19 共用；按官方孔图复核，避免螺丝顶压液晶背面；[京东搜索](https://search.jd.com/Search?keyword=M2%20%E5%B0%BC%E9%BE%99%20%E9%9A%94%E7%A6%BB%E6%9F%B1%20%E8%9E%BA%E4%B8%9D) | [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=M2%20%E5%B0%BC%E9%BE%99%20%E9%9A%94%E7%A6%BB%E6%9F%B1%20%E8%9E%BA%E4%B8%9D%20%E8%9E%BA%E6%AF%8D) | 待补真实购买页截图 |
| OPT-F08 | **【可选】黑色遮光泡棉条 + 可拆双面胶** | 1 份 | 10.00 | 用于边缘遮光、缓冲和线材固定，不压显示区或盖住收音孔；[京东搜索](https://search.jd.com/Search?keyword=%E9%BB%91%E8%89%B2%20%E9%81%AE%E5%85%89%20%E6%B3%A1%E6%A3%89%20%E8%83%B6%E6%9D%A1) | [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=%E9%BB%91%E8%89%B2%20%E9%81%AE%E5%85%89%20%E6%B3%A1%E6%A3%89%E6%9D%A1%20%E5%8F%8C%E9%9D%A2%E8%83%B6) | 待补真实购买页截图 |
| OPT-F09 | **【可选·可省】约 1mm 透明 PC/亚克力保护面片**，按最终开窗裁切 | 1 片 | 15.00 | 需要保护面时再买；先验证透光和反光。首版不要求触摸，覆片后的触摸不作为已支持能力；[京东搜索](https://search.jd.com/Search?keyword=1mm%20%E9%80%8F%E6%98%8E%20PC%20%E6%9D%BF%20%E5%AE%9A%E5%88%B6) | [淘宝精准搜索（非商品直链）](https://s.taobao.com/search?q=1mm%20%E9%80%8F%E6%98%8E%20PC%20%E4%BA%9A%E5%85%8B%E5%8A%9B%20%E6%9D%BF%20%E5%AE%9A%E5%88%B6) | 待补真实购买页截图 |
| OPT-F10 | **【可选】3D 打印屏幕托架、可换面框、线材固定及检修结构** | 1 套 | 待定 | 选择动态表情后需设计；与机器人头壳一起报价，按实物、原厂机械图及版本确定，避免与整壳费用重复计算 | 见前项采购入口 | 定制件，无固定商品截图 |
| OPT-F11 | 绿联20277 USB2.0 4口Hub，带供电口，1m | 1套 | 40.00 | USB串口方案下必配；确认电源及防倒灌能力、并发录音和串口稳定性 | [商品详情页](https://item.jd.com/product/Q9PTSvJhHy3Dssdv2T4DTA.html) | 待补真实购买页截图 |

可选套件预算：**300元**（F01–F09）；USB扩展方案另加40元，共340元；F10打印另计。
## 三、下单前核对
- K1 Mini选择4GB RAM + 32GB eMMC，确认板型、系统镜像及配件；建议先验证Linux下声卡、UART、GPIO。
- 12V DC主板供电与5V屏幕供电分开；不要用USB OTG代替主电源。
- 主板调试UART为PH2.54 3Pin，若需调试串口应额外核对对应3.3V TTL转接线；烧录使用Type-C OTG。
- [主板官方手册](https://doc.kickpi.com/products/beginner_guide/kickpi_k1mini/)；[官方购买渠道](https://www.kickpi.com/buy/)；[表情模块官方文档](https://docs.waveshare.net/ESP32-S3-Touch-LCD-2.8/)
- 现有京东候选链接沿用原表，实时库存和SKU未全部复核；淘宝精准搜索不是商品详情直链。
