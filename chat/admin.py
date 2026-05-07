from django.contrib import admin

from .models import ChatMessage, ChatSession


class ChatMessageInline(admin.TabularInline):
    model = ChatMessage
    extra = 0
    readonly_fields = ('role', 'content', 'intent', 'created_at')
    can_delete = False
    show_change_link = False
    ordering = ('created_at',)


@admin.register(ChatSession)
class ChatSessionAdmin(admin.ModelAdmin):
    list_display = ('id', 'user', 'language', 'started_at', 'last_activity_at')
    list_filter = ('language', 'last_activity_at')
    search_fields = ('id', 'user__username', 'user__email')
    readonly_fields = ('id', 'started_at', 'last_activity_at', 'preferences')
    inlines = [ChatMessageInline]
    ordering = ('-last_activity_at',)


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ('session', 'role', 'short_content', 'created_at')
    list_filter = ('role', 'created_at')
    search_fields = ('content', 'session__id')
    readonly_fields = ('session', 'role', 'content', 'intent', 'created_at')
    ordering = ('-created_at',)

    def short_content(self, obj):
        return (obj.content or '')[:80]
    short_content.short_description = 'content'
