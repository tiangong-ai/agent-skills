# 在本地复核表格

使用 Python 3.11+ 标准库。从实际安装目录运行下面的命令，文件名替换为用户授权的本地路径。命令只读指定输入，输出 JSON 到标准输出。先按下表选命令，只有需要派生表时才在获准的副本中整理。只读任务不能生成临时表时用原表可执行的检查或手工复核。

| 任务 | 命令及输入 |
|---|---|
| 查完整性、分布、重复、质控标志 | `python3 scripts/screen.py profile raw.csv --key sample --key time --missing NA` |
| 按组、独立单位或权重复算 | `python3 scripts/screen.py recalculate raw.csv --value result --group arm --replicate vessel` |
| 核对同口径数字，检验整数均值或比例 | [trace 和 grim 的字段、示例及禁用条件](numbers.md) |
| 量纲、物质平衡、分摊、反转或质控 | 下方各例。输入须严格按表头提供，id 唯一，locator 指向原始证据，保留原始值 |

## 输入边界与定位

先核原表数据字典。所有缺失代码（尤其是 0、-999、NA 等可能有其他含义的代码）须查明后标记，保留原列及映射。计算前把已确认的缺失转为空字段。分组键、实验单位 ID 或单位使用空白、?、-、null、none、n/a、unknown、未知、不详时会被视为缺失。保留有意义的前导零，避免用同一列同时充当值、权重或分组依据。

- 输入为 UTF-8 CSV（有表头）、JSON（字段一致的扁平对象数组，值为数字、文本或 null）或 `.xlsx --sheet "表名"`。表头唯一且两端无空格。最多 16 MiB、1024 列、25 万格（含标题），预先按完整比较组分批，避免拆散同一来源或重复键。输出含输入 SHA-256、模式、参数及记录数。首条数据的记录号为 2，JSON 第 i 个对象为 i+1；CSV 引号内换行不另计记录。保留派生行与原件的定位对照。输出可能含原始值与标识，分享前脱敏。
- XLSX 只读取指定可见工作表自 A1 起连续的矩形值，主要用于无样式数值和文本。拒绝含公式、合并、隐藏、自动筛选或不支持样式的选区所在表，以及含宏、外链部件等不支持的文件。存储数值不代表显示精度。涉及日期、百分比、尾零、隐藏信息、公式或缓存时，另用可信表格工具只读检查原件；不刷新链接或重算不受信代码。核实原始范围和显示文本后才导出值表。禁止为了通过解析而剥离宏。旧版 XLS、PDF、图像等需另行安全读取，不自动抽取。
- 工具拒绝时报告原因和未查范围。`profile` 的空白与额外指定缺失标记、非数值行、最小值、中位数、最大值、整行和组合键重复仅提示复查。标识符不当连续量解释，缺键行单列。测量限标志默认保留。数值运算使用有理数，输出十进制最多 24 位有效数字，近似值不增加测量精度。不可用某次退出码代替结论。
- `recalculate` 默认求 value 的合计、均值和样本标准差（n−1，单项为空）。可重复 `--group`。有 unit 列时各组内必须同单位。`--replicate` 指经设计确认的独立单位 ID，同一 ID 先取均值，再对各单位均值等权汇总，sum 也以单位均值为基础。ID 仅在各组内有效，跨组配对另核。`--weight` 另给非负权重列，只增加 weighted_mean 和 weight_sum，普通 SD 不加权。两选项互斥。有缺失或非数值时该组仅列 incomplete_rows，先核原因，不能自动剔除。不要合并不同基准、时期和处理条件。

## 单位与守恒

`python3 scripts/screen.py units factors.csv`

```csv
id,locator,value,unit,target
u1,Table1 A2,429.983,lbCO2e/MWh,kgCO2e/kWh
u2,Table2 C4,1,kWh,MJ
```

支持 mg/g/kg/t/lb（可接 CO2 或 CO2e）、mL/L/m3、J/kJ/MJ/GJ/Wh/kWh/MWh，以及这些单位构成的单层比。区分大小写与物质标识。只换算同类量。干湿基、低高位热值、密度、币种、气体表征等须先独立核实，不能仅改标签。

`python3 scripts/screen.py balance flows.csv --tolerance 0.1`

```csv
id,locator,group,kind,value,unit
i1,ledger A3,2024-Cu,in,100,kg
o1,ledger A4,2024-Cu,out,105,kg
s1,ledger D5-B5,2024-Cu,stock_change,-5,kg
```

每组一个核算边界、期间、物质与单位。进出按正方向输入非负值。存量变化带符号，确认不变才填 0。组内逐类相加，比较 |输入−输出−存量变化| 与指定绝对容差（含边界），不同容差分批运行。未规定容差可用 0 仅查精确闭合并说明。不得把未知损失填成残差消平。

## 分配映射

`python3 scripts/screen.py mapping crosswalk.csv`

```csv
id,locator,kind,source,target,share
s1,old A,source,A,,
s2,old B,source,B,,
t1,new X,target,,X,
t2,new Y,target,,Y,
l1,bridge 1,link,A,X,0.4
l2,bridge 2,link,A,Y,0.6
```

按独立母表声明 source 与 target，再放 link。代码作为文本保留。B 在例中未匹配。列出闲置目标、同一源目标重复、逐源份额和不等于 1 的项。仅用于全额分摊，正份额最大 1，不自动归一化。舍入与映射语义另查。重复边即使合计为 1 也要查原因。

## 共用参数敏感性

`python3 scripts/screen.py sensitivity comparisons.csv`

```csv
id,locator,low,high,a0,a1,b0,b1
c1,Model rows 4-5,0.3,0.7,0.2,2,0.7,1
```

按 A=a0+a1·f、B=b0+b1·f 在 [low,high] 比 A−B。reversal 为内部交叉，endpoint_tie 为端点相等，always_tied 为全等，stable 为区间内严格次序固定。crossing 可落在给定区间之外。注明 f、两结果的单位、范围依据及较优方向。不可拿两端情景推算概率。

## 实验质控

`python3 scripts/screen.py qc controls.csv`

```csv
id,locator,kind,x,y,reference,lower,upper,unit
r,B1 row4,recovery,12,3,10,80,110,mg/L
d,B1 row5,rpd,4,5,,0,20,mg/L
b,B1 row6,blank,0.05,,,0,0.04,mg/L
```

仅示例限值。每行附适用 SOP、样品基质、批次及控制界限的出处。x、y、reference 已同基准。回收率用加标后、原样、实际加标增量。平行样用 x、y，负值或双零为 undefined。二者限值用百分数，空白只读 x，限值同原单位。观察值与既定闭区间直接比较。近零、删失、需扣背景或需考虑不确定度的合格判定先读[实验核查](experiments.md)，不能直接采纳 within/outside。
