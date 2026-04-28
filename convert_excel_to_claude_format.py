import pandas as pd
import json

# 读取Excel文件
file_path = r'd:\dev\baby_agent_system\被动式功能设计.xlsx'
try:
    # 读取所有工作表
    xls = pd.ExcelFile(file_path)
    
    # 存储所有工作表的数据
    data_dict = {}
    
    for sheet_name in xls.sheet_names:
        # 读取工作表数据
        df = pd.read_excel(xls, sheet_name=sheet_name)
        
        # 将DataFrame转换为字典列表
        records = df.to_dict('records')
        data_dict[sheet_name] = records
    
    # 转换为JSON格式
    json_data = json.dumps(data_dict, ensure_ascii=False, indent=2)
    
    # 保存为JSON文件
    output_path = r'd:\dev\baby_agent_system\被动式功能设计_claude_format.json'
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(json_data)
    
    print(f"文件已成功转换并保存为: {output_path}")
    print("\n转换后的数据预览:")
    print(json_data[:1000] + '...' if len(json_data) > 1000 else json_data)
    
except Exception as e:
    print(f"处理过程中出现错误: {e}")
    import traceback
    traceback.print_exc()