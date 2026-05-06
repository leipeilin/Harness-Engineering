#!/usr/bin/env python3
"""Git提交消息规范检测脚本。

支持分析指定commit hash的提交消息是否符合规范。
"""

import argparse
import re
import subprocess
import sys
from datetime import datetime
from typing import Dict, List, Tuple, Optional


class CommitAnalyzer:
    """Git提交消息分析器。"""
    
    # 提交消息格式正则表达式
    COMMIT_REGEX = r'^(feat|fix|docs|style|refactor|test|chore|perf)(\(.+\))?: .{1,50}$'
    
    # 允许的范围列表
    ALLOWED_SCOPES = {
        'cli', 'agent', 'gate', 'tracing', 'mermaid', 'config', 'test', 'docs',
        'observability', 'performance', 'security', 'database', 'api'
    }
    
    def __init__(self):
        self.results = {}
    
    def get_commit_info(self, commit_hash: str) -> Dict:
        """获取指定提交的详细信息。"""
        try:
            # 获取提交消息
            result = subprocess.run(
                ['git', 'show', '--quiet', '--format=fuller', commit_hash],
                capture_output=True, text=True, check=True
            )
            
            lines = result.stdout.strip().split('\n')
            
            # 解析提交信息
            commit_info = {
                'hash': commit_hash,
                'message': '',
                'author': '',
                'date': '',
                'committer': '',
                'commit_date': ''
            }
            
            for line in lines:
                if line.startswith('commit '):
                    continue
                elif line.startswith('Author:'):
                    commit_info['author'] = line.replace('Author:', '').strip()
                elif line.startswith('AuthorDate:'):
                    commit_info['date'] = line.replace('AuthorDate:', '').strip()
                elif line.startswith('Commit:'):
                    commit_info['committer'] = line.replace('Commit:', '').strip()
                elif line.startswith('CommitDate:'):
                    commit_info['commit_date'] = line.replace('CommitDate:', '').strip()
                else:
                    # 提交消息主体
                    if not line.startswith('    '):
                        continue
                    commit_info['message'] += line[4:] + '\n'
            
            commit_info['message'] = commit_info['message'].strip()
            return commit_info
            
        except subprocess.CalledProcessError as e:
            print(f"❌ 无法获取提交信息: {e}")
            return None
    
    def analyze_commit_message(self, message: str) -> Dict:
        """分析提交消息是否符合规范。"""
        lines = message.split('\n')
        first_line = lines[0] if lines else ""
        
        analysis = {
            'valid': False,
            'issues': [],
            'warnings': [],
            'suggestions': [],
            'type': None,
            'scope': None,
            'subject': None
        }
        
        # 检查第一行格式
        match = re.match(self.COMMIT_REGEX, first_line)
        
        if not match:
            analysis['issues'].append("第一行格式不符合标准格式: <type>(<scope>): <subject>")
            analysis['suggestions'].append("使用标准格式: feat(cli): 描述新功能")
        else:
            analysis['valid'] = True
            analysis['type'] = match.group(1)
            
            # 提取范围
            if match.group(2):
                scope = match.group(2).strip('()')
                analysis['scope'] = scope
                
                # 检查范围是否在允许列表中
                if scope not in self.ALLOWED_SCOPES:
                    analysis['warnings'].append(f"范围 '{scope}' 不在常用范围列表中")
            
            # 提取主题
            subject_start = match.end()
            analysis['subject'] = first_line[subject_start:].strip()
        
        # 检查第一行长度
        if len(first_line) > 50:
            analysis['issues'].append(f"第一行长度超过50字符限制 (当前: {len(first_line)}字符)")
        
        # 检查主体行长度
        for i, line in enumerate(lines[1:], start=2):
            if len(line) > 72:
                analysis['issues'].append(f"第{i}行长度超过72字符限制 (当前: {len(line)}字符)")
        
        # 检查是否有空行分隔主体和页脚
        has_body = len(lines) > 1 and any(line.strip() for line in lines[1:])
        has_footer = any(line.startswith('Related:') or line.startswith('Fixes:') for line in lines)
        
        if has_body and has_footer and not any(not line.strip() for line in lines[1:]):
            analysis['warnings'].append("建议在主体和页脚之间添加空行分隔")
        
        return analysis
    
    def generate_suggestions(self, analysis: Dict, original_message: str) -> List[str]:
        """生成改进建议。"""
        suggestions = []
        
        if not analysis['valid']:
            # 尝试从原始消息推断类型和范围
            first_line = original_message.split('\n')[0]
            
            # 推断类型
            if 'feat' in first_line.lower() or '新增' in first_line or '实现' in first_line:
                suggested_type = 'feat'
            elif 'fix' in first_line.lower() or '修复' in first_line:
                suggested_type = 'fix'
            elif 'docs' in first_line.lower() or '文档' in first_line:
                suggested_type = 'docs'
            elif 'test' in first_line.lower() or '测试' in first_line:
                suggested_type = 'test'
            else:
                suggested_type = 'feat'  # 默认类型
            
            # 推断范围
            if 'cli' in first_line.lower() or '命令' in first_line:
                suggested_scope = 'cli'
            elif 'tracing' in first_line.lower() or '追踪' in first_line:
                suggested_scope = 'tracing'
            elif 'mermaid' in first_line.lower() or '图表' in first_line:
                suggested_scope = 'mermaid'
            elif 'observability' in first_line.lower() or '观测性' in first_line:
                suggested_scope = 'observability'
            else:
                suggested_scope = 'general'
            
            # 提取主题
            subject = first_line
            for keyword in ['Route C:', ':', '：']:
                if keyword in subject:
                    subject = subject.split(keyword, 1)[1].strip()
                    break
            
            suggested_message = f"{suggested_type}({suggested_scope}): {subject}"
            suggestions.append(f"建议格式: {suggested_message}")
        
        return suggestions
    
    def check_commit(self, commit_hash: str) -> Dict:
        """检查指定提交的规范符合度。"""
        commit_info = self.get_commit_info(commit_hash)
        
        if not commit_info:
            return {'error': f'无法获取提交 {commit_hash} 的信息'}
        
        analysis = self.analyze_commit_message(commit_info['message'])
        
        result = {
            'commit_info': commit_info,
            'analysis': analysis,
            'suggestions': self.generate_suggestions(analysis, commit_info['message'])
        }
        
        return result


def print_analysis_result(result: Dict, verbose: bool = False):
    """打印分析结果。"""
    if 'error' in result:
        print(f"❌ {result['error']}")
        return
    
    commit_info = result['commit_info']
    analysis = result['analysis']
    
    print(f"🔍 分析提交: {commit_info['hash'][:8]}")
    print(f"📅 提交时间: {commit_info['date']}")
    print(f"👤 作者: {commit_info['author']}")
    print()
    
    print("📝 提交消息:")
    print("-" * 50)
    print(commit_info['message'])
    print("-" * 50)
    print()
    
    # 分析结果
    if analysis['valid']:
        print("✅ 格式检查通过")
        if analysis['type']:
            print(f"📋 类型: {analysis['type']}")
        if analysis['scope']:
            print(f"🎯 范围: {analysis['scope']}")
        if analysis['subject']:
            print(f"📄 主题: {analysis['subject']}")
    else:
        print("❌ 格式检查未通过")
    
    # 显示问题
    if analysis['issues']:
        print("\n🚨 问题:")
        for issue in analysis['issues']:
            print(f"  • {issue}")
    
    if analysis['warnings']:
        print("\n⚠️  警告:")
        for warning in analysis['warnings']:
            print(f"  • {warning}")
    
    # 显示建议
    if result['suggestions']:
        print("\n💡 改进建议:")
        for suggestion in result['suggestions']:
            print(f"  • {suggestion}")
    
    # 详细分析
    if verbose:
        print("\n🔍 详细分析:")
        print(f"  第一行长度: {len(commit_info['message'].split('\\n')[0])}字符")
        print(f"  总行数: {len(commit_info['message'].split('\\n'))}")
        
        # 显示允许的范围
        print(f"  允许的范围: {', '.join(sorted(CommitAnalyzer.ALLOWED_SCOPES))}")


def main():
    """主函数。"""
    parser = argparse.ArgumentParser(description='Git提交消息规范检测工具')
    parser.add_argument('commit_hash', nargs='?', help='要检测的提交hash（默认为最新提交）')
    parser.add_argument('--verbose', '-v', action='store_true', help='显示详细分析信息')
    parser.add_argument('--list-scopes', action='store_true', help='显示允许的范围列表')
    parser.add_argument('--batch', action='store_true', help='批量检测多个提交')
    
    args = parser.parse_args()
    
    analyzer = CommitAnalyzer()
    
    if args.list_scopes:
        print("📋 允许的提交范围:")
        for scope in sorted(analyzer.ALLOWED_SCOPES):
            print(f"  • {scope}")
        return
    
    if not args.commit_hash:
        # 获取最新提交
        result = subprocess.run(
            ['git', 'log', '--format=%H', '-1'],
            capture_output=True, text=True, check=True
        )
        commit_hash = result.stdout.strip()
    else:
        commit_hash = args.commit_hash
    
    print("🚀 Git提交消息规范检测工具")
    print("=" * 60)
    
    result = analyzer.check_commit(commit_hash)
    print_analysis_result(result, args.verbose)
    
    print("\n" + "=" * 60)
    print("💡 提示: 使用 'git commit -t .gitmessage' 使用模板提交")
    print("📚 详细规范请参考: docs/git-commit-rules.md")


if __name__ == "__main__":
    main()