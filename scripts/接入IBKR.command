#!/bin/zsh
set -u
echo "IBKR 只读同步设置。请先在客户端门户准备好两份 XML 查询和 Flex 令牌。"
echo "设置说明位于项目 docs/broker-sync.md 文件。"
ssh -t -o StrictHostKeyChecking=yes -o ForwardAgent=no -o ClearAllForwardings=yes tct-sh 'docker exec -it boll-reminder python -m trade_sync.broker_sync configure'
result=$?
if (( result )); then
  echo "尚未完成接入，请根据上方信息检查查询或网络连接。"
fi
read -r "?按回车键关闭。"
exit "$result"
