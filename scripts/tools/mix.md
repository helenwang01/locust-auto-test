scripts/chatroom/start_chatroom_pressure.sh 500 10 40m 100 5 4 5 24 \
--chatroom-message-type text \
--chatroom-message-bytes 80 \
--chatroom-message-pattern repeat \
--chatroom-send-start-users-per-room 1 \
--chatroom-send-step-users-per-room 1 \
--chatroom-send-step-interval-s 180


SINGLECHAT_MESSAGE_BYTES=80 \
  SINGLECHAT_SEND_STEP_USERS=200 \
  SINGLECHAT_SEND_STEP_INTERVAL_S=60 \
  scripts/singlechat/start_singlechat_updated_pressure.sh 2400 50 40m  


GROUPCHAT_MESSAGE_BYTES=80 GROUPCHAT_MESSAGE_PATTERN=repeat \
  GROUPCHAT_GROUP_ID_SEED=10_group_1 \
  GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S=240 \
  scripts/groupchat/start_groupchat_online_all_pressure.sh 200 5 40m 1 3 200


要求：
1、要进行单聊、群聊、聊天室混合压测
2、被压端共1+master+6个worker。 可以在master上启动聊天室压测，在worker上启动单聊和群聊压测，
这个或者有更好的方案么
但是有个问题就是，群聊所在机器用户要从 yc1开始
单聊 yc4000开始
聊天室 yc3000开始。这些需要更新pod上配置


