import SwiftUI

struct ClaudeQuotaSummary: View {
    var usage: MissionClaudeUsage
    var body: some View {
        VStack(alignment:.leading, spacing:6) {
            HStack {
                Text("Claude").font(.subheadline.bold())
                Spacer(minLength:4)
                if usage.historical { Text(L("历史记录")).font(.caption).opacity(0.8) }
                Text(String(missionTime(usage.observed_at).prefix(11))).font(.caption2).monospacedDigit().opacity(0.8)
            }
            ForEach(usage.quota_windows) { window in
                HStack(spacing:5) {
                    Text(window.title)
                    Spacer(minLength:1)
                    if let reset = window.reset {
                        Text(String(missionTime(reset).prefix(11))).font(.caption2).opacity(0.8)
                            .help(L("下次刷新 ") + missionTime(reset))
                    }
                    Text(window.remaining.map{String(format:"%.1f%%",$0)} ?? "—").monospacedDigit().bold()
                }.font(.caption).lineLimit(1).minimumScaleFactor(0.85)
            }
        }
    }
}

struct MissionMenuPanel: View {
    @ObservedObject var model: MissionModel
    var openWindow:()->Void
    var openSettings:()->Void
    var quit:()->Void
    @State private var showResults=false
    var body: some View {
        VStack(spacing:0) {
        ScrollView {
        VStack(alignment:.leading,spacing:10) {
            HStack {
                HStack(spacing:8) { JuicerLogo(state:model.logoState).frame(width:32,height:32); Text(L("TOKEN榨汁机")).font(.headline) }
                Spacer()
                Text(model.snapshot?.usage?.account?.subscription ?? L("待识别")).font(.caption).foregroundStyle(.secondary)
            }
            VStack(alignment:.leading,spacing:8) {
                ForEach(model.snapshot?.usage?.visibleWindows ?? []) { window in
                    meter(window.title,quota:window.value)
                }
                if let note=model.snapshot?.usage?.availabilityNote {
                    Text(note).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal:false,vertical:true)
                } else if let note=model.snapshot?.usage?.missingWindowNote {
                    Text(note).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal:false,vertical:true)
                }
                if let credits=model.snapshot?.usage?.reset_credits {
                    Text(L("可用重置次数：%@",credits.displayCount)).font(.caption).foregroundStyle(.secondary)
                }
                if model.quotaStale {
                    Label(model.hasQuotaReading ? L("额度待同步 · 上次记录") : L("额度待同步"),systemImage:"clock").font(.caption).foregroundStyle(.orange)
                }
            }
            if let claude = model.snapshot?.claude_usage {
                Divider()
                ClaudeQuotaSummary(usage:claude)
            }
            if model.snapshot?.monitorOnly == true { Label(L("仅监测"),systemImage:"eye").font(.caption) }
            if model.snapshot?.monitorOnly != true || !model.paused {
            HStack(spacing:8) {
                Button(model.paused ? L("开始榨汁") : L("暂停榨汁")) { model.setGlobalAutomatic(model.paused) }.frame(maxWidth:.infinity).disabled(model.paused && model.snapshot?.control_available == false)
                if model.snapshot?.monitorOnly != true {
                Button(L("暂停所有任务")) { model.pauseAllTasks() }.frame(maxWidth:.infinity).disabled(model.snapshot?.control_available == false)
                    .help(L("暂停允许接管的执行中任务，并关闭全局自动控制。手动暂停的任务需手动恢复。"))
                }
            }.controlSize(.small).disabled(model.busy || !model.connected || model.snapshot?.bulk_pause?.state == "pending" || model.snapshot?.bulk_pause?.state == "processing")
            }
            if let result=model.snapshot?.bulk_pause {
                HStack {
                    Text(L("暂停 %@ · 跳过 %@ · 待处理 %@",String(result.paused),String(result.skipped),String(result.failed))).font(.caption).foregroundStyle(result.failed>0 ? .orange : .secondary)
                    Spacer()
                    Button(L("查看结果")) { showResults=true }.font(.caption).buttonStyle(.plain)
                }
            }
            if !model.notice.isEmpty {
                Text(L(model.notice)).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                    .fixedSize(horizontal:false,vertical:true)
            }
            if !model.connectionError.isEmpty {
                Label(L(model.connectionError),systemImage:"exclamationmark.triangle").font(.caption).foregroundStyle(.orange)
                    .fixedSize(horizontal:false,vertical:true)
            }
            Divider()
            Button(action:openWindow) { Label(L("打开任务管家"),systemImage:"macwindow").frame(maxWidth:.infinity,alignment:.leading) }.buttonStyle(.plain)
            Button(action:openSettings) { Label(L("设置"),systemImage:"gearshape").frame(maxWidth:.infinity,alignment:.leading) }.buttonStyle(.plain)
            HStack { Text(L("语言")).font(.callout); Spacer(); Picker(L("语言"),selection:$model.language) { Text(L("简体中文")).tag("zh"); Text("English").tag("en") }.labelsHidden().frame(width:180) }
            HStack { Text(L("外观")).font(.callout); Spacer(); Picker(L("外观"),selection:$model.theme) { Text(L("跟随系统")).tag("system"); Text(L("浅色")).tag("light"); Text(L("深色")).tag("dark") }.labelsHidden().frame(width:180) }
            HStack {Text(L("主题色")).font(.callout);Spacer();Picker(L("主题色"),selection:$model.accent) {ForEach(MissionAccent.allCases,id:\.rawValue) {choice in Text(choice.title).tag(choice.rawValue)}}.labelsHidden().frame(width:180)}
        }.padding(20).frame(maxWidth:.infinity,alignment:.leading)
        }
        Divider()
        HStack {
            Label(model.connected ? L("后台已连接") : L("后台未连接"),systemImage:model.connected ? "circle.fill" : "exclamationmark.circle").font(.caption).foregroundStyle(.secondary)
            Spacer()
            Button(action:quit) {
                HStack(spacing:7) { Label(L("退出任务管家"),systemImage:"power"); Text("⌘Q").foregroundStyle(.secondary) }
            }.buttonStyle(.plain).font(.callout).keyboardShortcut("q",modifiers:.command)
        }.padding(.horizontal,20).padding(.vertical,14)
        }.frame(width:400,height:570).background(Color(nsColor:.windowBackgroundColor)).preferredColorScheme(model.colorScheme).tint(model.tint)
        .sheet(isPresented:$showResults) {
            VStack(alignment:.leading,spacing:16) {
                HStack { Text(L("暂停所有任务")).font(.title2.bold()); Spacer(); Button(L("完成")) { showResults=false } }
                Text(L("暂停允许接管的执行中任务，并关闭全局自动控制。手动暂停的任务需手动恢复。")).font(.callout).foregroundStyle(.secondary)
                List(model.snapshot?.bulk_pause?.items ?? []) { item in
                    VStack(alignment:.leading,spacing:6) {
                        Text(model.snapshot?.codexTasks.first(where:{$0.id==item.thread_id})?.name ?? item.thread_id).fontWeight(.medium)
                        Text(L(item.state=="paused" ? "已暂停" : item.state=="skipped" ? "已跳过" : "暂停失败")).foregroundStyle(item.state=="failed" ? Color.orange : .secondary)
                        if let reason=item.reason { Text(L(reason)).font(.caption).foregroundStyle(.secondary).textSelection(.enabled) }
                    }.padding(.vertical,6)
                }.frame(height:260)
            }.padding(24).frame(width:540).preferredColorScheme(model.colorScheme).tint(model.tint)
        }
    }
    func meter(_ title:String,quota:MissionQuota?) -> some View {
        VStack(alignment:.leading,spacing:6) {
            HStack {
                Text(L(title)).font(.callout)
                Spacer()
                if let reset = quota?.reset {
                    Text(L("下次刷新 ") + String(missionTime(reset).prefix(11))).font(.caption).foregroundStyle(.secondary)
                }
                Text(quota?.validRemaining.map { String(format:"%.1f%%",$0) } ?? L("未提供")).font(.callout.bold()).monospacedDigit() }
            if let remaining=quota?.validRemaining {
                ProgressView(value:remaining,total:100).tint(remaining<=10 ? .orange : .accentColor)
            }

        }
    }
}
