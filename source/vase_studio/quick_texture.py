"""Model-aware, explicitly heuristic texture controls; no printer settings change."""
import math
from copy import copy

def replace(value, **changes):
    result=copy(value)
    for key,item in changes.items():setattr(result,key,item)
    return result
import tkinter as tk
from tkinter import ttk, filedialog
import threading
import json
from .weave import amp_limits


def density_bounds(model, p):
    start=max(0, min(model.n_layers-1, int(p.flat_h/model.layer_height)))
    length=model.min_perimeter(from_layer=start) or model.min_perimeter()
    maximum=min(200, int(length/2.))
    if maximum < 3:
        raise ValueError("截面过小，无法容纳至少 3 个单元；请查看模型与参数诊断")
    return length, maximum


def density_count(model, p, value):
    length, maximum=density_bounds(model,p)
    # A physical cell-width sweep, rather than 3..200 regardless of model size.
    width=24.-18.*max(0.,min(1.,float(value)/100.))
    return max(3,min(maximum,round(length/width)))


def amplitude_band(model,p):
    rec,_,hard,_=amp_limits(model,p)
    lower=.0001 if p.amp_mode=='relative' else .05
    upper=min(rec*.95,hard*.8)
    if upper < lower:
        raise ValueError("当前模型可用起伏范围过小，请用数字参数精调并检查模型")
    return lower,upper


def quick_parameters(model,p,kind,value):
    t=max(0.,min(1.,float(value)/100.))
    if p.amp_mode=='none':
        raise ValueError("保留原始轮廓模式不叠加纹理；请先选择一种起伏方式")
    if kind=='density':
        result=replace(p,n=density_count(model,p,value))
        lo,hi=amplitude_band(model,result)
        key='amp_ratio' if result.amp_mode=='relative' else 'amp'
        return replace(result,**{key:max(lo,min(hi,getattr(result,key)))})
    if kind=='shift':return replace(p,band_shift=t)
    if kind not in ('amplitude','opening'):raise ValueError('未知的直观调节选项')
    lo,hi=amplitude_band(model,p)
    key='amp_ratio' if p.amp_mode=='relative' else 'amp'
    return replace(p,**{key:lo+(hi-lo)*t})


class QuickTexture:
    def _build_quick_texture(self,panel):
        self._quick_applying=False
        self._quick_job=None
        self._quick_vars={}
        self._quick_scales=[]
        self._quick_labels={}
        self._quick_frames={}
        self._openness_cancel=None
        self._openness_result=None
        self._openness_signature=None
        self._openness_window=None
        self._label(panel,"直观调节",11,bold=True).pack(anchor='w',pady=(0,6))
        self._label(panel,"拖动后联动下方数字；精调时直接修改数字。",9,wraplength=300).pack(anchor='w',pady=(0,8))
        self.var_quick_mode=tk.StringVar(master=self.root,value='起伏＋错位（直接）')
        self.cb_quick_mode=ttk.Combobox(panel,textvariable=self.var_quick_mode,state='readonly',values=['起伏＋错位（直接）','镂空倾向（计算）'])
        self.cb_quick_mode.pack(fill='x',pady=(0,10))
        self.cb_quick_mode.bind('<<ComboboxSelected>>',lambda e:self._sync_quick_texture())
        self._editors.append((self.cb_quick_mode,'readonly'))
        for key,title,left,right in [('density','花纹疏密','疏 · 大单元','密 · 小单元'),('amplitude','起伏强弱','弱','强'),('shift','每带错位','0 · 对齐','1 · 一周期'),('opening','镂空倾向 · 先计算依据','本次较紧实','本次较透空')]:
            group=tk.Frame(panel,bg=panel.cget('bg'));group.pack(fill='x')
            self._quick_frames[key]=group
            label=self._label(group,title,9)
            label.pack(anchor='w')
            self._quick_labels[key]=label
            var=tk.DoubleVar(master=self.root,value=50)
            self._quick_vars[key]=var
            scale=ttk.Scale(group,from_=0,to=100,variable=var,command=lambda v,k=key:self._quick_changed(k,v))
            scale.pack(fill='x',pady=(3,0))
            self._quick_scales.append(scale)
            row=tk.Frame(group,bg=panel.cget('bg'));row.pack(fill='x',pady=(0,8))
            self._label(row,left,9).pack(side='left');self._label(row,right,9).pack(side='right')
        self.lbl_quick_note=self._label(panel,"错位逐带累积；接近0.5不保证更镂空。",9,wraplength=300)
        self.lbl_quick_note.pack(anchor='w',pady=(0,12))
        self._quick_frames['opening'].pack_forget()
        self.btn_openness=ttk.Button(panel,text='计算镂空依据 / 联合搜索…',command=self.on_openness)
        self.btn_openness.pack(fill='x',pady=(0,6))
        self.lbl_openness=self._label(panel,'按需扫描，不随拖动反复计算；结果不会自动应用。',9,wraplength=300)
        self.lbl_openness.pack(anchor='w',pady=(0,12))
        ttk.Separator(panel).pack(fill='x',pady=(0,12))

    def _sync_quick_texture(self):
        if not hasattr(self,'_quick_scales'):return
        calculated=self.var_quick_mode.get()=='镂空倾向（计算）'
        for key in ('amplitude','shift','opening'):
            visible=(key=='opening')==calculated
            group=self._quick_frames[key]
            if visible:group.pack(fill='x',before=self.lbl_quick_note)
            else:group.pack_forget()
        enabled=self.model is not None and not self.busy and self.var_amp_mode.get()!='保留原始轮廓'
        for scale in self._quick_scales:scale.configure(state='normal' if enabled else 'disabled')
        self.btn_openness.configure(state='normal' if enabled and self.model.printable else 'disabled')
        stale=self._openness_result is None or self._openness_signature!=self._openness_key()
        if self._openness_result is not None:
            if stale:
                self.lbl_openness.configure(text='参数或模型已改变，旧建议已失效；请重新计算。')
                if (hasattr(self,'_openness_apply') and self._openness_window is not None
                    and self._openness_window.winfo_exists()):self._openness_apply.configure(state='disabled')
        calibrated=not stale and self._openness_range()[1]-self._openness_range()[0]>1e-5
        self._quick_scales[3].configure(state='normal' if enabled and calibrated else 'disabled')
        if enabled and self.var_shift_gradient.get():self._quick_scales[2].configure(state='disabled')
        if not enabled:return
        try:
            p=self._read_params(self.model)
            length,_=density_bounds(self.model,p)
            lo,hi=amplitude_band(self.model,p)
            value=p.amp_ratio if p.amp_mode=='relative' else p.amp
            self._quick_vars['density'].set(max(0,min(100,(24-length/max(3,p.n))/18*100)))
            self._quick_vars['amplitude'].set(max(0,min(100,(value-lo)/max(hi-lo,1e-12)*100)))
            self._quick_vars['shift'].set(max(0,min(100,p.band_shift*100)))
            self._quick_labels['density'].configure(text=f'花纹疏密 · {p.n} 单元 / 圈')
            unit=f'{value*100:.2f}%' if p.amp_mode=='relative' else f'{value:.3f} mm'
            self._quick_labels['amplitude'].configure(text=f'起伏强弱 · {unit}')
            self._quick_labels['shift'].configure(text=f'每带错位 · {p.band_shift:.3f} cell'+('（渐变中，请精调）' if p.band_shift_top is not None else ''))
            if calibrated:
                low,high=self._openness_range()
                self._quick_labels['opening'].configure(text=f'镂空倾向 · 本次可见透空 {100*low:.2f}%～{100*high:.2f}%')
                match=next((r for r in self._openness_result['candidates'] if abs(r['shift']-p.band_shift)<1e-7 and abs(r['amplitude']-(p.amp_ratio if p.amp_mode=='relative' else p.amp))<1e-8),None)
                if match:self._quick_vars['opening'].set(100*(match['mean_fraction']-low)/(high-low))
            else:self._quick_labels['opening'].configure(text='镂空倾向 · 请先计算或重新计算依据')
        except (ValueError,OverflowError):pass

    def _quick_changed(self,kind,value):
        if self._quick_applying or not self.model or self.busy:return
        if self._quick_job:self.root.after_cancel(self._quick_job)
        self._quick_job=self.root.after(160,lambda:self._apply_quick_texture(kind,value))

    def _apply_quick_texture(self,kind,value):
        self._quick_job=None
        if not self.model or self.busy:return
        if kind=='opening':
            if self._openness_result is None or self._openness_signature!=self._openness_key():
                self.lbl_quick_note.configure(text='先点击计算依据；模型或参数改变后需要重新计算。');return
            low,high=self._openness_range()
            if high-low<=1e-5:return
            target=low+(high-low)*max(0,min(1,float(value)/100))
            row=min(self._openness_result['candidates'],key=lambda r:(abs(r['mean_fraction']-target),r['shift']))
            self._apply_openness_pair(row)
            self.lbl_quick_note.configure(text=f'目标透空 {100*target:.2f}% → 已测候选 {100*row["mean_fraction"]:.2f}%；同步起伏＋错位。离散候选，不保证覆盖每个百分比；导出仍须逐圈校验。')
            return
        try:
            p=self._read_params(self.model)
            q=quick_parameters(self.model,p,kind,value)
        except (ValueError,OverflowError) as error:
            self.lbl_quick_note.configure(text=str(error));return
        self._quick_applying=True
        previous=self._setting_defaults
        self._setting_defaults=True
        try:
            self.var_n.set(str(q.n))
            if q.amp_mode=='relative':self.var_amp_ratio.set(f'{q.amp_ratio*100:.6f}')
            else:self.var_amp.set(f'{q.amp:.6f}')
            if kind=='shift':
                self.var_shift.set(f'{q.band_shift:.3f}')
        finally:
            self._setting_defaults=previous
            self._quick_applying=False
        self._params_changed()
        self._sync_quick_texture()
        notes={'density':'已调整单元数量，必要时收小起伏。','shift':'仅调整每带错位，0.48与0.52不会合并。'}
        self.lbl_quick_note.configure(text=notes.get(kind,'仅调整起伏，保留错位和渐变。')+'起伏与错位都不等于开孔率；过渡开启时0和1不必等效。')

    def _openness_key(self):
        if self.model is None:return None
        try:
            return (id(self.model),json.dumps(vars(self._read_params(self.model)),sort_keys=True),
                self._line_w(),self._layer_h(),self._printer_key(),self.var_continuous.get())
        except (ValueError,OverflowError,KeyError):return None

    def _openness_range(self):
        if not self._openness_result:return (0.,0.)
        scores=[r['mean_fraction'] for r in self._openness_result['candidates']]
        return min(scores),max(scores)

    def _apply_openness_pair(self,row):
        previous=self._setting_defaults;self._setting_defaults=True
        try:
            self.var_shift.set(f'{row["shift"]:.10f}')
            if row['amplitude_key']=='amp_ratio':self.var_amp_ratio.set(f'{row["amplitude"]*100:.10f}')
            else:self.var_amp.set(f'{row["amplitude"]:.10f}')
        finally:self._setting_defaults=previous
        # A selection from this calibration may retain its table. Any unrelated
        # manual edit invalidates it through the ordinary full parameter key.
        self._openness_signature=self._openness_key()
        self._params_changed()
        self._update_preview()

    def on_openness(self):
        if self.busy or self.model is None:return
        try:
            p=self._read_params(self.model)
            if p.band_shift_top is not None:raise ValueError('请先在精细设置手动关闭顶部错位渐变；计算不会替你覆盖渐变')
            if not self.var_continuous.get():raise ValueError('本指标仅针对底部开口的连续单线外壁；请先启用连续走线')
            p,_,issues,_=self._validate_all()
            errors=[i.msg for i in issues if i.level=='error']
            if errors:raise ValueError(errors[0])
            width=self._line_w()
            if abs(self._layer_h()-self.model.layer_height)>1e-8:raise ValueError('层高已改变，请先重新分析模型')
        except (ValueError,OverflowError,KeyError) as error:
            self.lbl_openness.configure(text=str(error));return
        self._openness_result=None
        self._openness_signature=self._openness_key()
        self._openness_cancel=threading.Event()
        self._openness_dialog()
        self.set_busy(True,'计算镂空依据…')
        # Only the worker owns its OpenGL context; no Tk access from threads.
        model=self.model;event=self._openness_cancel
        def worker():
            from .porosity_analysis import analyze_openness
            try:
                result=analyze_openness(model,p,width,cancel=event,
                    progress=lambda value,text:self.q.put(('openness_progress',(value,text))))
                self.q.put(('openness_done',result))
            except InterruptedError as error:self.q.put(('openness_cancelled',str(error)))
            except Exception as error:self.q.put(('openness_error',str(error)))
        threading.Thread(target=worker,name='vase-openness-search',daemon=True).start()

    def _openness_dialog(self):
        old=self._openness_window
        if old is not None and old.winfo_exists():old.destroy()
        win=self._openness_window=tk.Toplevel(self.root)
        win.title('镂空计算依据 · 起伏与错位联合扫描 · KoroWeave v0.8.3')
        scale=self.ui_scale
        w=min(round(820*scale),self.root.winfo_screenwidth()-80)
        h=min(round(730*scale),self.root.winfo_screenheight()-150)
        win.geometry(f'{w}x{h}');win.minsize(min(w,round(680*scale)),min(h,round(530*scale)))
        padding=round(18*scale)
        frame=ttk.Frame(win,padding=padding);frame.pack(fill='both',expand=True)
        ttk.Label(frame,text='计算镂空倾向的模型依据',font=('Microsoft YaHei',15,'bold')).pack(anchor='w')
        intro=ttk.Label(frame,text='联合扫描起伏与错位；保持单元、波形、线宽、层高和每带圈数不变。\n比较四个固定侧壁视角；百分比是透明像素比例，不是实际开孔率。',wraplength=w-2*padding)
        intro.pack(anchor='w',pady=(8,12))
        self._openness_status=ttk.Label(frame,text='准备计算…',wraplength=w-2*padding)
        self._openness_status.pack(anchor='w',pady=(0,8))
        ttk.Style(win).configure('Openness.Treeview',rowheight=round(28*scale))
        self._openness_tree=ttk.Treeview(frame,columns=('shift','amplitude','mean','range','delta'),show='headings',height=3,selectmode='browse',style='Openness.Treeview')
        for key,title,width in [('shift','错位 / cell',90),('amplitude','起伏 / mm或%',110),('mean','四视角均值',110),('range','视角最小～最大',150),('delta','采样变化 / 百分点',145)]:
            self._openness_tree.heading(key,text=title);self._openness_tree.column(key,width=round(width*scale),anchor='center')
        self._openness_tree.pack(fill='x',pady=(0,10))
        # Reserve the action row before the expandable explanation so buttons
        # remain visible on smaller windows and high-DPI desktops.
        buttons=ttk.Frame(frame);buttons.pack(side='bottom',fill='x',pady=(12,0))
        content=ttk.Frame(frame);content.pack(fill='both',expand=True)
        self._openness_text=tk.Text(content,wrap='word',height=8,font=('Microsoft YaHei',10))
        scroll=ttk.Scrollbar(content,command=self._openness_text.yview)
        scroll.pack(side='right',fill='y');self._openness_text.configure(yscrollcommand=scroll.set)
        self._openness_text.pack(side='left',fill='both',expand=True)
        self._openness_text.insert('1.0','正在后台生成全部圈的路径。可以取消；原参数保持不变。\n不会每次拖动相机或控制条都重新运行。')
        self._openness_text.configure(state='disabled')
        self._openness_apply=ttk.Button(buttons,text='应用选中起伏＋错位',state='disabled',command=self._apply_openness)
        self._openness_apply.pack(side='left')
        self._openness_save=ttk.Button(buttons,text='保存计算报告…',state='disabled',command=self._save_openness)
        self._openness_save.pack(side='left',padx=8)
        self._openness_stop=ttk.Button(buttons,text='取消计算',command=lambda:self._openness_cancel.set())
        self._openness_stop.pack(side='right')
        def dismiss():
            if self._openness_cancel is not None:self._openness_cancel.set()
            win.destroy()
        win.protocol('WM_DELETE_WINDOW',dismiss)
        win.bind('<Configure>',lambda event:(intro.configure(wraplength=max(200,win.winfo_width()-2*padding)),
            self._openness_status.configure(wraplength=max(200,win.winfo_width()-2*padding))) if event.widget==win else None)

    def _openness_event(self,kind,data):
        exists=self._openness_window is not None and self._openness_window.winfo_exists()
        if kind=='openness_progress':
            value,text=data
            self.pbar.configure(value=value*100)
            self.lbl_state.configure(text=text)
            if exists:self._openness_status.configure(text=text)
            return
        self.set_busy(False,'镂空依据计算完成' if kind=='openness_done' else '镂空计算已结束')
        if kind!='openness_done':
            self.lbl_openness.configure(text=str(data));self.log(str(data))
            if exists:
                self._openness_status.configure(text=str(data))
                self._openness_stop.configure(state='disabled')
            return
        self._openness_result=data
        valid=self._openness_signature==self._openness_key()
        best=data['best'];base=data['current']
        text=f'扫描建议 {best["shift"]:.3f} cell · 可见透空均值 {best["mean_fraction"]*100:.2f}%；镂空条现可使用。非全局最大值。'
        self.lbl_openness.configure(text=text if valid else '模型或参数改变，结果已失效，请重新计算。')
        self.log(text)
        if not exists:return
        self._openness_status.configure(text=f'已测{len(data["candidates"])}个候选，精细复核{len(data["finalists"])}个；原错位 {base["shift"]:.3f} 的均值 {base["mean_fraction"]*100:.2f}%。')
        for i,row in enumerate(data['finalists']):
            amplitude=f'{row["amplitude"]*100:.3f}%' if row['amplitude_key']=='amp_ratio' else f'{row["amplitude"]:.3f}mm'
            self._openness_tree.insert('', 'end',iid=str(i),values=(f'{row["shift"]:.3f}',amplitude,f'{100*row["mean_fraction"]:.2f}%',
                f'{100*row["min_fraction"]:.2f}%～{100*row["max_fraction"]:.2f}%',f'{row["sampling_difference_pp"]:.3f}'))
        self._openness_tree.selection_set('0')
        note=(f'目标：四个固定中央侧壁窗口中，透明像素比例的平均值。\n'
              f'方位：0° / 45° / 90° / 135°；仰角 {data["elevation_degrees"]:.2f}°，按模型高宽比限制，避开敞口。\n'
              f'候选：当前起伏下错位0～1每0.05粗扫，含0.48与0.52；额外三档起伏以0.1错位粗扫，高分附近以0.01细化。不是连续全域最优。\n'
              f'完整 {data["layers"]} 圈 / {data["path_points"]:,} 点，未抽层。推荐项已逐圈检查自交、折返与平台边界。\n'
              f'线宽 {data["line_width_mm"]:.3f} mm；层高 {data["layer_height_mm"]:.3f} mm；用时 {data["seconds"]:.1f}s。\n'
              f'原始候选几何拒绝记录 {len(data["excluded"])} 条。\n'
              '采样变化只反映两档分辨率的差异，不是物理误差上限；视角窗口以固定原始轮廓遮罩测量。\n'
              '这不是壁面开孔率、材料透光率或实机成功率，不模拟下垂和粘接。应用后仍需原有校验与导出检查。\n'
              '镂空条中的其余候选只抽查部分截面自交；导出仍逐圈校验，可能拒绝某些组合。\n'
              '手动改变模型、起伏、波形、错位等条件后建议失效；选择本次已测组合可继续使用。报告含全部候选、剔除理由和测量条件。')
        self._openness_text.configure(state='normal');self._openness_text.delete('1.0','end');self._openness_text.insert('1.0',note);self._openness_text.configure(state='disabled')
        self._openness_apply.configure(state='normal' if valid else 'disabled')
        self._openness_save.configure(state='normal');self._openness_stop.configure(state='disabled')
        self.pbar.configure(value=100)
        self._sync_quick_texture()

    def _apply_openness(self):
        if self.busy or self._openness_result is None:return
        if self._openness_signature!=self._openness_key():
            self._openness_status.configure(text='参数或模型已改变，不能应用旧建议，请重新计算。')
            self._openness_apply.configure(state='disabled');return
        chosen=self._openness_tree.selection()
        if not chosen:return
        row=self._openness_result['finalists'][int(chosen[0])]
        self._apply_openness_pair(row)
        self._openness_status.configure(text=f'已应用起伏与 {row["shift"]:.3f} cell错位；导出前请重新校验。')

    def _save_openness(self):
        if self._openness_result is None:return
        path=filedialog.asksaveasfilename(parent=self._openness_window,title='保存镂空依据报告',defaultextension='.json',filetypes=[('JSON报告','*.json')])
        if path:
            try:
                with open(path,'w',encoding='utf-8') as f:json.dump(self._openness_result,f,ensure_ascii=False,indent=2,allow_nan=False)
                self._openness_status.configure(text='已保存完整计算报告')
            except OSError as error:self._openness_status.configure(text='保存失败：'+str(error))
