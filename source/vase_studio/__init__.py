# -*- coding: utf-8 -*-
"""Vase Studio —— 编织路径工作台。

模块划分：
    stl.py      STL 读取、网格水密性与连通性、单位识别
    slicer.py   平面切片 -> 闭合轮廓、等弧长重采样、自交检测
    model.py    模型分析（敞口容器 / 通筒 识别 + 可打印性检查）
    weave.py    编织纹理（波形、振幅渐入、分带错位）+ 参数校验
    gcode.py    G-code 生成与机型启动流程
    studio_ui.py  当前工作台界面
    cli.py      命令行（批量生成 / 自测）
"""

__version__ = "0.8.3"
__edition__ = "正式发布版"
